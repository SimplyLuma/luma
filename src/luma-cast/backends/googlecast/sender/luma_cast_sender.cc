// SPDX-License-Identifier: MPL-2.0
//
// luma-cast-googlecast-sender: one Google Cast Streaming (mirroring) session.
//
// Started by luma-cast-googlecast (one process per session). Built against
// Open Screen's libcast (BSD-3-Clause, https://chromium.googlesource.com/openscreen),
// following the session workflow of its standalone sender
// (cast/standalone_sender/looping_file_cast_agent.cc), but streaming frames
// the Luma Cast core has already captured and encoded (LCF1, see
// docs/architecture/luma-cast-backends.md section 5.1) instead of a file.
//
// Workflow: TLS to the receiver (port 8009) -> Cast device authentication
// against Google's Cast root CA and CRL (or --developer-certificate in tests)
// -> LAUNCH the Cast Streaming app -> virtual connection -> "connected" event
// -> "stream" command with the frame socket -> OFFER/ANSWER -> RTP.
//
// Control channel: fd $LUMA_CAST_CONTROL_FD, newline-delimited JSON both ways;
// the frame socket arrives as SCM_RIGHTS on the "stream" command.

#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <format>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "cast/common/channel/cast_message_handler.h"
#include "cast/common/channel/cast_socket_message_port.h"
#include "cast/common/channel/connection_namespace_handler.h"
#include "cast/common/channel/message_util.h"
#include "cast/common/channel/virtual_connection_router.h"
#include "cast/common/public/cast_socket.h"
#include "cast/common/public/cast_streaming_app_ids.h"
#include "cast/common/public/trust_store.h"
#include "cast/sender/public/sender_socket_factory.h"
#include "cast/streaming/public/constants.h"
#include "cast/streaming/public/encoded_frame.h"
#include "cast/streaming/public/environment.h"
#include "cast/streaming/public/sender.h"
#include "cast/streaming/public/sender_session.h"
#include "cast/streaming/public/statistics.h"
#include "json/value.h"
#include "platform/api/time.h"
#include "platform/api/tls_connection_factory.h"
#include "platform/base/error.h"
#include "platform/base/ip_address.h"
#include "platform/impl/logging.h"
#include "platform/impl/platform_client_posix.h"
#include "platform/impl/task_runner.h"
#include "util/alarm.h"
#include "util/chrono_helpers.h"
#include "util/json/json_helpers.h"
#include "util/json/json_serialization.h"

namespace luma {
namespace {

using openscreen::ByteView;
using openscreen::Clock;
using openscreen::Error;
using openscreen::ErrorOr;
using openscreen::IPEndpoint;
using openscreen::TaskRunner;
using openscreen::TaskRunnerImpl;
using openscreen::TlsConnectionFactory;
namespace cast = openscreen::cast;
namespace json = openscreen::json;

constexpr uint32_t kMaxPayload = 16 * 1024 * 1024;
constexpr uint8_t kKindVideo = 1;
constexpr uint8_t kKindAudio = 2;
constexpr uint8_t kKindFormat = 3;
constexpr uint8_t kKindEnd = 4;
constexpr uint8_t kFlagKeyframe = 1;

constexpr auto kHeartbeatInterval = std::chrono::seconds(5);
constexpr auto kHeartbeatTimeout = std::chrono::seconds(15);
constexpr auto kStatsInterval = std::chrono::seconds(1);
constexpr auto kKeyframeRequestSpacing = std::chrono::milliseconds(250);
constexpr auto kConnectTimeout = std::chrono::seconds(12);

int g_control_fd = -1;
std::mutex g_control_mutex;
bool g_verbose = false;

// -- control channel ----------------------------------------------------------------------------

void Emit(const Json::Value& event) {
  ErrorOr<std::string> text = json::Stringify(event);
  if (text.is_error()) {
    return;
  }
  std::string line = text.value();
  line.erase(std::remove(line.begin(), line.end(), '\n'), line.end());
  line.push_back('\n');
  std::lock_guard<std::mutex> lock(g_control_mutex);
  size_t offset = 0;
  while (offset < line.size()) {
    ssize_t written = send(g_control_fd, line.data() + offset, line.size() - offset, MSG_NOSIGNAL);
    if (written < 0 && errno == EINTR) {
      continue;
    }
    if (written <= 0) {
      return;
    }
    offset += static_cast<size_t>(written);
  }
}

void EmitSimple(const char* name) {
  Json::Value event;
  event["event"] = name;
  Emit(event);
}

void EmitLog(const std::string& message) {
  Json::Value event;
  event["event"] = "log";
  event["message"] = message;
  Emit(event);
}

struct Command {
  Json::Value body;
  int fd = -1;
};

// Blocking reader for the control socket; delivers whole lines (and any passed fd).
class ControlReader {
 public:
  explicit ControlReader(int fd) : fd_(fd) {}

  // Returns false on EOF or error.
  bool Next(Command* out) {
    while (true) {
      size_t newline = buffer_.find('\n');
      if (newline != std::string::npos) {
        std::string line = buffer_.substr(0, newline);
        buffer_.erase(0, newline + 1);
        ErrorOr<Json::Value> parsed = json::Parse(line);
        if (parsed.is_error() || !parsed.value().isObject()) {
          continue;
        }
        out->body = std::move(parsed.value());
        out->fd = -1;
        if (!pending_fds_.empty()) {
          out->fd = pending_fds_.front();
          pending_fds_.erase(pending_fds_.begin());
        }
        return true;
      }
      char data[65536];
      char control[CMSG_SPACE(sizeof(int) * 4)];
      iovec iov{data, sizeof(data)};
      msghdr message{};
      message.msg_iov = &iov;
      message.msg_iovlen = 1;
      message.msg_control = control;
      message.msg_controllen = sizeof(control);
      ssize_t received = recvmsg(fd_, &message, MSG_CMSG_CLOEXEC);
      if (received < 0 && errno == EINTR) {
        continue;
      }
      if (received <= 0) {
        return false;
      }
      // The backend attaches at most one descriptor per command, so one control
      // header is all there is (CMSG_NEXTHDR is not declared by every sysroot).
      if (cmsghdr* header = CMSG_FIRSTHDR(&message); header != nullptr) {
        if (header->cmsg_level == SOL_SOCKET && header->cmsg_type == SCM_RIGHTS) {
          size_t count = (header->cmsg_len - CMSG_LEN(0)) / sizeof(int);
          for (size_t i = 0; i < count; ++i) {
            int passed;
            std::memcpy(&passed, CMSG_DATA(header) + i * sizeof(int), sizeof(int));
            pending_fds_.push_back(passed);
          }
        }
      }
      buffer_.append(data, static_cast<size_t>(received));
    }
  }

 private:
  int fd_;
  std::string buffer_;
  std::vector<int> pending_fds_;
};

// -- LCF1 frames ----------------------------------------------------------------------------------

struct Lcf1Frame {
  uint8_t kind = 0;
  uint8_t flags = 0;
  int64_t pts_ns = 0;
  int64_t capture_ns = 0;
  uint32_t sequence = 0;
  std::vector<uint8_t> payload;
};

bool ReadExactly(int fd, uint8_t* data, size_t size) {
  size_t offset = 0;
  while (offset < size) {
    ssize_t got = read(fd, data + offset, size - offset);
    if (got < 0 && errno == EINTR) {
      continue;
    }
    if (got <= 0) {
      return false;
    }
    offset += static_cast<size_t>(got);
  }
  return true;
}

template <typename T>
T ReadLittle(const uint8_t* data) {
  T value{};
  for (size_t i = 0; i < sizeof(T); ++i) {
    value |= static_cast<T>(static_cast<std::make_unsigned_t<T>>(data[i])) << (8 * i);
  }
  return value;
}

// Returns false at end of stream or on a malformed stream.
bool ReadFrame(int fd, Lcf1Frame* frame) {
  uint8_t header[32];
  if (!ReadExactly(fd, header, sizeof(header))) {
    return false;
  }
  if (std::memcmp(header, "LCF1", 4) != 0) {
    EmitLog("frame stream is not LCF1");
    return false;
  }
  frame->kind = header[4];
  frame->flags = header[5];
  frame->pts_ns = ReadLittle<int64_t>(header + 8);
  frame->capture_ns = ReadLittle<int64_t>(header + 16);
  const uint32_t size = ReadLittle<uint32_t>(header + 24);
  frame->sequence = ReadLittle<uint32_t>(header + 28);
  if (size > kMaxPayload) {
    EmitLog("LCF1 payload too large");
    return false;
  }
  frame->payload.resize(size);
  return size == 0 || ReadExactly(fd, frame->payload.data(), size);
}

std::optional<cast::VideoCodec> VideoCodecFromName(const std::string& name) {
  if (name == "h264") return cast::VideoCodec::kH264;
  if (name == "vp8") return cast::VideoCodec::kVp8;
  if (name == "vp9") return cast::VideoCodec::kVp9;
  if (name == "av1") return cast::VideoCodec::kAv1;
  return std::nullopt;
}

Clock::time_point MonotonicToClock(int64_t capture_ns) {
  // Open Screen's Clock on POSIX is CLOCK_MONOTONIC based, but convert through an
  // offset measured now so a different epoch can never produce absurd times.
  timespec now_spec{};
  clock_gettime(CLOCK_MONOTONIC, &now_spec);
  const int64_t now_ns = int64_t{now_spec.tv_sec} * 1000000000 + now_spec.tv_nsec;
  const int64_t age_ns = std::clamp<int64_t>(now_ns - capture_ns, 0, 5000000000);
  return Clock::now() - std::chrono::duration_cast<Clock::duration>(std::chrono::nanoseconds(age_ns));
}

struct StreamParams {
  std::string codec;
  int width = 1920;
  int height = 1080;
  int fps = 30;
  int bitrate = 5000000;
  std::string audio;
  int latency_ms = 150;

  static StreamParams From(const Json::Value& body) {
    StreamParams params;
    params.codec = body["codec"].asString();
    params.width = std::max(160, body["width"].asInt());
    params.height = std::max(120, body["height"].asInt());
    params.fps = std::clamp(body["fps"].asInt(), 1, 60);
    params.bitrate = std::max(300000, body["bitrate"].asInt());
    params.audio = body["audio"].asString();
    params.latency_ms = std::clamp(body["latency-ms"].asInt(), 80, 400);
    return params;
  }

  bool NeedsRenegotiation(const StreamParams& other) const {
    return codec != other.codec || width != other.width || height != other.height ||
           fps != other.fps || audio != other.audio;
  }
};

// -- the session ----------------------------------------------------------------------------------

class Agent final : public cast::SenderSocketFactory::Client,
                    public cast::VirtualConnectionRouter::SocketErrorHandler,
                    public cast::ConnectionNamespaceHandler::VirtualConnectionPolicy,
                    public cast::CastMessageHandler,
                    public cast::SenderSession::Client,
                    public cast::SenderStatsClient,
                    public cast::Sender::Observer {
 public:
  Agent(TaskRunner& task_runner, std::unique_ptr<cast::TrustStore> trust_store, std::function<void()> done)
      : task_runner_(task_runner),
        done_(std::move(done)),
        connection_handler_(router_, *this),
        socket_factory_(*this, task_runner_, std::move(trust_store), cast::CastCRLTrustStore::Create()),
        connection_factory_(TlsConnectionFactory::CreateFactory(socket_factory_, task_runner_)),
        message_port_(router_),
        heartbeat_alarm_(&Clock::now, task_runner_),
        stats_alarm_(&Clock::now, task_runner_),
        timeout_alarm_(&Clock::now, task_runner_),
        stop_alarm_(&Clock::now, task_runner_) {
    router_.AddHandlerForLocalId(cast::kPlatformSenderId, this);
    socket_factory_.set_factory(connection_factory_.get());
  }

  ~Agent() override {
    StopFrameReader();
  }

  void Connect(IPEndpoint endpoint) {
    endpoint_ = endpoint;
    timeout_alarm_.ScheduleFromNow([this] { Finish("no-answer", "timed out connecting"); }, kConnectTimeout);
    socket_factory_.Connect(endpoint, cast::SenderSocketFactory::DeviceMediaPolicy::kIncludesVideo, &router_);
  }

  // Called on the task runner for every control command.
  void OnCommand(Command command) {
    const std::string cmd = command.body["cmd"].asString();
    if (cmd == "stop") {
      if (command.fd >= 0) close(command.fd);
      RequestStop();
    } else if (cmd == "stream") {
      if (command.fd < 0) {
        Finish("backend-failed", "stream command without a frame socket");
        return;
      }
      if (frame_fd_ >= 0) {
        close(command.fd);
        return;
      }
      params_ = StreamParams::From(command.body);
      if (!VideoCodecFromName(params_.codec)) {
        close(command.fd);
        Finish("unsupported-source", "codec " + params_.codec);
        return;
      }
      frame_fd_ = command.fd;
      StartFrameReader();
      Negotiate();
    } else if (cmd == "update") {
      if (command.fd >= 0) close(command.fd);
      StreamParams next = StreamParams::From(command.body);
      const bool renegotiate = next.NeedsRenegotiation(params_);
      params_ = next;
      if (renegotiate && remote_connection_) {
        Negotiate();
      }
    } else if (command.fd >= 0) {
      close(command.fd);
    }
  }

  void OnControlClosed() {
    EmitLog("control channel closed; stopping");
    RequestStop();
  }

  // Called on the task runner for every frame read from the core.
  void OnFrame(Lcf1Frame frame) {
    if (finished_) return;
    if (frame.kind == kKindEnd) {
      return;
    }
    if (frame.kind == kKindFormat) {
      return;  // formats are also announced by "update"; nothing to do per frame
    }
    if (frame.kind == kKindVideo) {
      SendVideo(std::move(frame));
    } else if (frame.kind == kKindAudio) {
      SendAudio(std::move(frame));
    }
  }

  void OnFramesEnded() {
    // The core closed the stream: it is stopping, and a "stop" command follows.
  }

 private:
  // SenderSocketFactory::Client
  void OnConnected(cast::SenderSocketFactory*, const IPEndpoint& endpoint,
                   std::unique_ptr<cast::CastSocket> socket) override {
    if (message_port_.GetSocketId() != cast::ToCastSocketId(nullptr)) {
      return;
    }
    EmitLog("TLS and device authentication succeeded");
    message_port_.SetSocket(socket->GetWeakPtr());
    router_.TakeSocket(this, std::move(socket));
    platform_connection_.emplace(cast::VirtualConnection{cast::kPlatformSenderId, cast::kPlatformReceiverId,
                                                         message_port_.GetSocketId()});
    connection_handler_.OpenRemoteConnection(*platform_connection_,
                                             [this](bool ok) { OnPlatformOpened(ok); });
    last_heard_ = Clock::now();
    ScheduleHeartbeat();
  }

  void OnError(cast::SenderSocketFactory*, const IPEndpoint&, const Error& error) override {
    std::string message = std::format("connection failed: {}", error.ToString());
    // Authentication failures are not "didn't answer": the device answered and
    // could not prove it is a genuine Cast device.
    const bool auth = error.code() >= Error::Code::kCastV2PeerCertEmpty &&
                      error.code() <= Error::Code::kCastV2SignatureEmpty;
    Finish(auth ? "backend-failed" : "no-answer", message);
  }

  // VirtualConnectionRouter::SocketErrorHandler
  void OnClose(cast::CastSocket*) override {
    Finish(streaming_ ? "lost-connection" : "no-answer", "receiver closed the connection");
  }
  void OnError(cast::CastSocket*, const Error& error) override {
    Finish(streaming_ ? "lost-connection" : "backend-failed", "socket error: " + error.ToString());
  }

  // ConnectionNamespaceHandler::VirtualConnectionPolicy
  bool IsConnectionAllowed(const cast::VirtualConnection&) const override { return true; }

  // CastMessageHandler
  void OnMessage(cast::VirtualConnectionRouter* router, cast::CastSocket* socket,
                 cast::proto::CastMessage message) override {
    last_heard_ = Clock::now();
    if (message_port_.GetSocketId() == cast::ToCastSocketId(socket) && !message_port_.source_id().empty() &&
        message_port_.source_id() == message.destination_id()) {
      message_port_.OnMessage(router, socket, std::move(message));
      return;
    }
    if (message.destination_id() != cast::kPlatformSenderId && message.destination_id() != cast::kBroadcastId) {
      return;
    }
    if (message.payload_type() != cast::proto::CastMessage::STRING) {
      return;
    }
    ErrorOr<Json::Value> payload = json::Parse(cast::GetPayload(message));
    if (payload.is_error() || !payload.value().isObject()) {
      return;
    }
    const Json::Value& body = payload.value();
    if (message.namespace_() == cast::kHeartbeatNamespace) {
      if (body[cast::kMessageKeyType].asString() == "PING" && platform_connection_) {
        router_.Send(cast::VirtualConnection{cast::kPlatformSenderId, message.source_id(), message_port_.GetSocketId()},
                     cast::MakeSimpleUTF8Message(cast::kHeartbeatNamespace, R"({"type":"PONG"})"));
      }
      return;
    }
    if (message.namespace_() != cast::kReceiverNamespace) {
      return;
    }
    if (cast::HasType(body, cast::CastMessageType::kReceiverStatus)) {
      HandleReceiverStatus(body);
    } else if (cast::HasType(body, cast::CastMessageType::kLaunchError)) {
      const std::string reason = body[cast::kMessageKeyReason].asString();
      Finish(reason == "NOT_ALLOWED" || reason == "CANCELLED" ? "declined" : "receiver-busy",
             "LAUNCH_ERROR " + reason);
    } else if (cast::HasType(body, cast::CastMessageType::kInvalidRequest)) {
      EmitLog("receiver says INVALID_REQUEST: " + body[cast::kMessageKeyReason].asString());
    }
  }

  void OnPlatformOpened(bool ok) {
    if (!ok) {
      Finish("no-answer", "receiver refused the platform connection");
      return;
    }
    const std::string launch = std::format(
        R"({{"type":"LAUNCH","requestId":{},"appId":"{}","language":"en-US","supportedAppTypes":["WEB"]}})",
        next_request_id_++, cast::GetCastStreamingAudioVideoAppId());
    router_.Send(*platform_connection_, cast::MakeSimpleUTF8Message(cast::kReceiverNamespace, launch));
  }

  void HandleReceiverStatus(const Json::Value& status) {
    const Json::Value& apps = status[cast::kMessageKeyStatus][cast::kMessageKeyApplications];
    const Json::Value details = apps.isArray() && apps.size() > 0 ? apps[0] : Json::Value();
    const std::string app_id = details.isObject() ? details[cast::kMessageKeyAppId].asString() : "";
    if (app_id != cast::GetCastStreamingAudioVideoAppId()) {
      if (launched_) {
        stop_alarm_.Cancel();
        Finish("", stop_requested_ ? "stopped" : "receiver stopped the cast");
      }
      return;
    }
    launched_ = true;
    const std::string session_id = details[cast::kMessageKeySessionId].asString();
    if (session_id.empty()) {
      Finish("backend-failed", "receiver gave no session id");
      return;
    }
    if (app_session_id_.empty()) {
      app_session_id_ = session_id;
    } else if (app_session_id_ != session_id) {
      Finish("", "another sender took over the receiver");
      return;
    }
    if (remote_connection_) {
      return;
    }
    const std::string transport = details[cast::kMessageKeyTransportId].asString();
    if (transport.empty()) {
      Finish("backend-failed", "receiver gave no transport id");
      return;
    }
    remote_connection_.emplace(cast::VirtualConnection{cast::MakeUniqueSessionId("luma_cast_sender"), transport,
                                                       message_port_.GetSocketId()});
    connection_handler_.OpenRemoteConnection(*remote_connection_, [this](bool ok) { OnAppOpened(ok); });
  }

  void OnAppOpened(bool ok) {
    if (!remote_connection_) return;
    if (!ok) {
      Finish("receiver-busy", "could not open messaging to the streaming app");
      return;
    }
    timeout_alarm_.Cancel();
    environment_ = std::make_unique<cast::Environment>(&Clock::now, task_runner_, IPEndpoint{});
    session_ = std::make_unique<cast::SenderSession>(cast::SenderSession::Configuration{
        endpoint_.address, *this, environment_.get(), &message_port_, remote_connection_->local_id,
        remote_connection_->peer_id, /*use_android_rtp_hack=*/false, /*enable_dscp=*/true});
    session_->SetStatsClient(this);

    // What every Cast Streaming receiver accepts. The real limits arrive in
    // the ANSWER; the core adapts through bitrate hints and keyframe requests.
    Json::Value receiver;
    Json::Value video(Json::arrayValue);
    video.append("h264");
    video.append("vp8");
    receiver["video-codecs"] = video;
    Json::Value profiles(Json::arrayValue);
    profiles.append("constrained-baseline");
    profiles.append("main");
    profiles.append("high");
    receiver["h264-profiles"] = profiles;
    receiver["h264-max-level"] = "4.1";
    Json::Value mode(Json::arrayValue);
    mode.append(1920);
    mode.append(1080);
    mode.append(30.0);
    receiver["preferred-mode"] = mode;
    receiver["max-framerate"] = 30.0;
    receiver["min-bitrate"] = 300000;
    receiver["max-bitrate"] = 10000000;
    Json::Value audio(Json::arrayValue);
    audio.append("opus");
    receiver["audio-codecs"] = audio;
    Json::Value rates(Json::arrayValue);
    rates.append(48000);
    receiver["audio-rates"] = rates;
    receiver["audio-channels"] = 2;
    receiver["render-latency-ms"] = 100;
    Json::Value event;
    event["event"] = "connected";
    event["receiver"] = receiver;
    Emit(event);
  }

  void Negotiate() {
    if (!session_ || finished_) return;
    video_sender_.reset();
    audio_sender_.reset();
    negotiated_ = false;
    cast::VideoCaptureConfig video{
        .codec = *VideoCodecFromName(params_.codec),
        .max_frame_rate = {params_.fps, 1},
        .max_bit_rate = params_.bitrate,
        .resolutions = {{params_.width, params_.height}},
        .target_playout_delay = std::chrono::milliseconds(params_.latency_ms)};
    std::vector<cast::AudioCaptureConfig> audio;
    if (params_.audio == "opus") {
      audio.push_back(cast::AudioCaptureConfig{.codec = cast::AudioCodec::kOpus,
                                               .channels = 2,
                                               .bit_rate = 128000,
                                               .sample_rate = 48000,
                                               .target_playout_delay = std::chrono::milliseconds(params_.latency_ms)});
    }
    Error error = session_->Negotiate(std::move(audio), {video});
    if (!error.ok()) {
      Finish("backend-failed", "OFFER failed: " + error.ToString());
    }
  }

  // SenderSession::Client
  void OnNegotiated(const cast::SenderSession*, cast::SenderSession::ConfiguredSenders senders,
                    cast::capture_recommendations::Recommendations recommendations) override {
    if (!senders.video_sender) {
      Finish("unsupported-source", "receiver accepted no video stream");
      return;
    }
    video_sender_ = std::move(senders.video_sender);
    audio_sender_ = std::move(senders.audio_sender);
    video_sender_->SetObserver(this);
    negotiated_ = true;
    waiting_for_keyframe_ = true;
    send_playout_delay_ = true;
    if (!streaming_) {
      streaming_ = true;
      EmitSimple("streaming");
      ScheduleStats();
    }
    EmitLog(std::format("negotiated {} {}x{}@{}{}", params_.codec, params_.width, params_.height, params_.fps,
                        audio_sender_ ? " + opus" : ""));
    RequestKeyframe(true);
  }

  void OnError(const cast::SenderSession*, const Error& error) override {
    Finish(streaming_ ? "lost-connection" : "backend-failed", "session error: " + error.ToString());
  }

  // SenderStatsClient
  void OnStatisticsUpdated(const cast::SenderStats& stats) override {
    const auto& v = stats.video_statistics;
    latest_sent_kbps_ = v[static_cast<size_t>(cast::StatisticType::kPacketTransmissionRateKbps)];
    latest_network_ms_ = v[static_cast<size_t>(cast::StatisticType::kAvgNetworkLatencyMs)];
    latest_late_frames_ = v[static_cast<size_t>(cast::StatisticType::kNumLateFrames)];
  }

  // Sender::Observer
  void OnFrameCanceled(cast::FrameId) override {}
  void OnPictureLost() override { RequestKeyframe(true); }

  void RequestKeyframe(bool force) {
    const auto now = Clock::now();
    if (!force && now - last_keyframe_request_ < kKeyframeRequestSpacing) return;
    last_keyframe_request_ = now;
    EmitSimple("keyframe");
  }

  void SendVideo(Lcf1Frame frame) {
    if (!negotiated_ || !video_sender_) return;
    const bool keyframe = frame.flags & kFlagKeyframe;
    if (waiting_for_keyframe_ && !keyframe) {
      ++frames_dropped_;
      RequestKeyframe(false);
      return;
    }
    const auto rtp = cast::RtpTimeTicks::FromTimeSinceOrigin<std::chrono::microseconds>(
        std::chrono::microseconds(frame.pts_ns / 1000), cast::kRtpVideoTimebase);
    if (video_sender_->GetInFlightMediaDuration(rtp) > video_sender_->GetMaxInFlightMediaDuration()) {
      // The network is behind: drop until the next keyframe rather than build latency.
      ++frames_dropped_;
      waiting_for_keyframe_ = true;
      RequestKeyframe(false);
      return;
    }
    if (!keyframe && video_sender_->NeedsKeyFrame()) {
      RequestKeyframe(false);
    }
    const cast::FrameId frame_id = video_sender_->GetNextFrameId();
    const Clock::time_point captured = frame.capture_ns > 0 ? MonotonicToClock(frame.capture_ns) : Clock::now();
    cast::EncodedFrame encoded(
        keyframe ? cast::EncodedFrame::Dependency::kKeyFrame : cast::EncodedFrame::Dependency::kDependent, frame_id,
        keyframe ? frame_id : last_video_frame_id_, rtp, captured,
        send_playout_delay_ ? std::chrono::milliseconds(params_.latency_ms) : std::chrono::milliseconds(0), captured,
        Clock::now(), ByteView(frame.payload.data(), frame.payload.size()));
    if (video_sender_->EnqueueFrame(encoded) != cast::Sender::OK) {
      ++frames_dropped_;
      waiting_for_keyframe_ = true;
      RequestKeyframe(true);
      return;
    }
    send_playout_delay_ = false;
    waiting_for_keyframe_ = false;
    last_video_frame_id_ = frame_id;
  }

  void SendAudio(Lcf1Frame frame) {
    if (!negotiated_ || !audio_sender_) return;
    const auto rtp = cast::RtpTimeTicks::FromTimeSinceOrigin<std::chrono::microseconds>(
        std::chrono::microseconds(frame.pts_ns / 1000), 48000);
    if (audio_sender_->GetInFlightMediaDuration(rtp) > audio_sender_->GetMaxInFlightMediaDuration()) {
      return;
    }
    const cast::FrameId frame_id = audio_sender_->GetNextFrameId();
    const Clock::time_point captured = frame.capture_ns > 0 ? MonotonicToClock(frame.capture_ns) : Clock::now();
    cast::EncodedFrame encoded(cast::EncodedFrame::Dependency::kKeyFrame, frame_id, frame_id, rtp, captured,
                               std::chrono::milliseconds(0), captured, Clock::now(),
                               ByteView(frame.payload.data(), frame.payload.size()));
    [[maybe_unused]] auto result = audio_sender_->EnqueueFrame(encoded);
  }

  void ScheduleHeartbeat() {
    heartbeat_alarm_.ScheduleFromNow(
        [this] {
          if (finished_ || !platform_connection_) return;
          if (Clock::now() - last_heard_ > kHeartbeatTimeout) {
            Finish(streaming_ ? "lost-connection" : "no-answer", "receiver stopped answering heartbeats");
            return;
          }
          router_.Send(*platform_connection_, cast::MakeSimpleUTF8Message(cast::kHeartbeatNamespace, R"({"type":"PING"})"));
          ScheduleHeartbeat();
        },
        kHeartbeatInterval);
  }

  void ScheduleStats() {
    stats_alarm_.ScheduleFromNow(
        [this] {
          if (finished_ || !session_) return;
          Json::Value event;
          event["event"] = "stats";
          if (video_sender_) {
            event["round-trip-ms"] = static_cast<Json::UInt>(
                std::chrono::duration_cast<std::chrono::milliseconds>(video_sender_->GetCurrentRoundTripTime()).count());
          }
          event["sent-bitrate"] = static_cast<Json::UInt>(std::max(0.0, latest_sent_kbps_) * 1000.0);
          event["receiver-latency-ms"] = static_cast<Json::UInt>(std::max(0.0, latest_network_ms_));
          event["frames-dropped"] = static_cast<Json::UInt64>(frames_dropped_);
          Emit(event);
          const int bandwidth = session_->GetEstimatedNetworkBandwidth();
          if (bandwidth > 0) {
            const int target = std::clamp(bandwidth * 8 / 10, 300000, 10000000);
            if (last_hint_ == 0 || std::abs(target - last_hint_) > last_hint_ / 10) {
              last_hint_ = target;
              Json::Value hint;
              hint["event"] = "bitrate";
              hint["bps"] = target;
              Emit(hint);
            }
          }
          ScheduleStats();
        },
        kStatsInterval);
  }

  void StartFrameReader() {
    const int fd = frame_fd_;
    reader_ = std::thread([this, fd] {
      while (!reader_stop_.load()) {
        auto frame = std::make_unique<Lcf1Frame>();
        if (!ReadFrame(fd, frame.get())) {
          break;
        }
        task_runner_.PostTask([this, f = std::move(frame)]() mutable { OnFrame(std::move(*f)); });
      }
      task_runner_.PostTask([this] { OnFramesEnded(); });
    });
  }

  void StopFrameReader() {
    reader_stop_.store(true);
    if (frame_fd_ >= 0) {
      shutdown(frame_fd_, SHUT_RDWR);
    }
    if (reader_.joinable()) {
      reader_.join();
    }
    if (frame_fd_ >= 0) {
      close(frame_fd_);
      frame_fd_ = -1;
    }
  }

  void RequestStop() {
    if (stop_requested_ || finished_) {
      if (!finished_ && !launched_) Finish("", "stopped");
      return;
    }
    stop_requested_ = true;
    if (!app_session_id_.empty() && platform_connection_) {
      const std::string stop = std::format(R"({{"type":"STOP","requestId":{},"sessionId":"{}"}})",
                                           next_request_id_++, app_session_id_);
      router_.Send(*platform_connection_, cast::MakeSimpleUTF8Message(cast::kReceiverNamespace, stop));
      stop_alarm_.ScheduleFromNow([this] { Finish("", "stopped"); }, std::chrono::milliseconds(700));
      return;
    }
    Finish("", "stopped");
  }

  // Tears everything down once and reports the result.
  void Finish(const std::string& code, const std::string& message) {
    if (finished_) return;
    finished_ = true;
    heartbeat_alarm_.Cancel();
    stats_alarm_.Cancel();
    timeout_alarm_.Cancel();
    stop_alarm_.Cancel();
    video_sender_.reset();
    audio_sender_.reset();
    session_.reset();
    environment_.reset();
    if (platform_connection_) {
      auto connection = *platform_connection_;
      platform_connection_.reset();
      connection_handler_.CloseRemoteConnection(connection);
    }
    if (remote_connection_) {
      auto connection = *remote_connection_;
      remote_connection_.reset();
      connection_handler_.CloseRemoteConnection(connection);
    }
    if (message_port_.GetSocketId() != cast::ToCastSocketId(nullptr)) {
      router_.CloseSocket(message_port_.GetSocketId());
      message_port_.SetSocket({});
    }
    Json::Value event;
    event["event"] = "ended";
    event["code"] = code;
    event["message"] = message;
    Emit(event);
    if (done_) {
      auto done = std::move(done_);
      done();
    }
  }

  TaskRunner& task_runner_;
  std::function<void()> done_;
  cast::VirtualConnectionRouter router_;
  cast::ConnectionNamespaceHandler connection_handler_;
  cast::SenderSocketFactory socket_factory_;
  std::unique_ptr<TlsConnectionFactory> connection_factory_;
  cast::CastSocketMessagePort message_port_;
  openscreen::Alarm heartbeat_alarm_;
  openscreen::Alarm stats_alarm_;
  openscreen::Alarm timeout_alarm_;
  openscreen::Alarm stop_alarm_;

  IPEndpoint endpoint_{};
  std::optional<cast::VirtualConnection> platform_connection_;
  std::optional<cast::VirtualConnection> remote_connection_;
  std::string app_session_id_;
  int next_request_id_ = 1;
  bool launched_ = false;
  bool stop_requested_ = false;
  bool finished_ = false;
  bool streaming_ = false;
  bool negotiated_ = false;
  bool waiting_for_keyframe_ = true;
  bool send_playout_delay_ = true;
  Clock::time_point last_heard_{};
  Clock::time_point last_keyframe_request_{};

  std::unique_ptr<cast::Environment> environment_;
  std::unique_ptr<cast::SenderSession> session_;
  std::unique_ptr<cast::Sender> video_sender_;
  std::unique_ptr<cast::Sender> audio_sender_;
  cast::FrameId last_video_frame_id_;
  StreamParams params_;

  int frame_fd_ = -1;
  std::thread reader_;
  std::atomic<bool> reader_stop_{false};

  uint64_t frames_dropped_ = 0;
  double latest_sent_kbps_ = 0;
  double latest_network_ms_ = 0;
  double latest_late_frames_ = 0;
  int last_hint_ = 0;
};

void Usage() {
  std::fprintf(stderr,
               "usage: luma-cast-googlecast-sender --endpoint ADDR:PORT [--developer-certificate PEM]\n"
               "       [--sender-name NAME] [--session-id ID] [--verbose]\n"
               "Started by luma-cast-googlecast; the control socket is $LUMA_CAST_CONTROL_FD.\n");
}

int Main(int argc, char** argv) {
  std::string endpoint_text;
  std::string developer_certificate;
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    auto value = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
    if (arg == "--endpoint") {
      endpoint_text = value();
    } else if (arg == "--developer-certificate") {
      developer_certificate = value();
    } else if (arg == "--sender-name" || arg == "--session-id") {
      value();  // for logs of the parent; accepted for forward compatibility
    } else if (arg == "--verbose") {
      g_verbose = true;
    } else {
      Usage();
      return 2;
    }
  }
  const char* control = std::getenv("LUMA_CAST_CONTROL_FD");
  g_control_fd = control ? std::atoi(control) : -1;
  if (g_control_fd < 0 || endpoint_text.empty()) {
    Usage();
    return 2;
  }
  ErrorOr<IPEndpoint> endpoint = IPEndpoint::Parse(endpoint_text);
  if (endpoint.is_error()) {
    EmitLog("bad endpoint " + endpoint_text);
    Json::Value event;
    event["event"] = "ended";
    event["code"] = "no-answer";
    event["message"] = "bad endpoint";
    Emit(event);
    return 2;
  }
  signal(SIGPIPE, SIG_IGN);
  openscreen::SetLogLevel(g_verbose ? openscreen::LogLevel::kVerbose : openscreen::LogLevel::kWarning);

  std::unique_ptr<cast::TrustStore> trust_store;
  if (!developer_certificate.empty()) {
    trust_store = cast::TrustStore::CreateInstanceFromPemFile(developer_certificate);
    if (!trust_store) {
      Json::Value event;
      event["event"] = "ended";
      event["code"] = "backend-failed";
      event["message"] = "cannot read developer certificate";
      Emit(event);
      return 2;
    }
  } else {
    trust_store = cast::CastTrustStore::Create();
  }

  auto* const task_runner = new TaskRunnerImpl(&Clock::now);
  openscreen::PlatformClientPosix::Create(openscreen::milliseconds(20), std::unique_ptr<TaskRunnerImpl>(task_runner));

  std::unique_ptr<Agent> agent;
  task_runner->PostTask([&] {
    agent = std::make_unique<Agent>(*task_runner, std::move(trust_store), [&] { task_runner->RequestStopSoon(); });
    agent->Connect(endpoint.value());
  });

  std::thread control_thread([task_runner, &agent] {
    ControlReader reader(g_control_fd);
    Command command;
    while (reader.Next(&command)) {
      task_runner->PostTask([&agent, c = std::move(command)]() mutable {
        if (agent) {
          agent->OnCommand(std::move(c));
        } else if (c.fd >= 0) {
          close(c.fd);
        }
      });
      command = Command{};
    }
    task_runner->PostTask([&agent] {
      if (agent) agent->OnControlClosed();
    });
  });

  task_runner->RunUntilStopped();
  // Stop reading commands, then destroy the agent on the task runner, as libcast
  // requires (its TLS factory checks the thread in its destructor).
  shutdown(g_control_fd, SHUT_RD);
  control_thread.join();
  task_runner->PostTask([&] {
    agent.reset();
    task_runner->RequestStopSoon();
  });
  task_runner->RunUntilStopped();
  openscreen::PlatformClientPosix::ShutDown();
  return 0;
}

}  // namespace
}  // namespace luma

int main(int argc, char** argv) {
  return luma::Main(argc, argv);
}
