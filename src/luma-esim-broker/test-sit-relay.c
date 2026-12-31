/* SPDX-License-Identifier: Apache-2.0
 * The relay maps each owned-FD wire request to one sit-lpa stdio JSON line and
 * back; this test plays lpac on fd 3 and sit-lpa on the pipes. */
#include "luma-owned-apdu-wire.h"
#include <gio/gio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int lpac;
static GDataInputStream *json_in;
static GOutputStream *json_out;

static void request(guint32 seq,guint32 op,const guint8 *data,guint32 len){
  guint8 frame[LUMA_APDU_HEADER+64];
  luma_wire_put(frame,LUMA_APDU_MAGIC);luma_wire_put(frame+4,seq);luma_wire_put(frame+8,op);luma_wire_put(frame+12,len);
  if(len)memcpy(frame+LUMA_APDU_HEADER,data,len);
  g_assert_cmpint(send(lpac,frame,LUMA_APDU_HEADER+len,0),==,LUMA_APDU_HEADER+len);
}
static void expect_json(const char *line,const char *answer){
  g_autofree char *got=g_data_input_stream_read_line(json_in,NULL,NULL,NULL);
  g_assert_cmpstr(got,==,line);
  g_assert_true(g_output_stream_write_all(json_out,answer,strlen(answer),NULL,NULL,NULL));
  g_assert_true(g_output_stream_write_all(json_out,"\n",1,NULL,NULL,NULL));
  g_assert_true(g_output_stream_flush(json_out,NULL,NULL));
}
static void expect_reply(guint32 seq,guint32 result,const guint8 *data,guint32 len){
  guint8 frame[LUMA_APDU_HEADER+64];
  ssize_t n=recv(lpac,frame,sizeof frame,0);
  g_assert_cmpint(n,==,LUMA_APDU_HEADER+len);
  g_assert_cmpuint(luma_wire_get(frame),==,LUMA_APDU_MAGIC);
  g_assert_cmpuint(luma_wire_get(frame+4),==,seq);
  g_assert_cmpuint(luma_wire_get(frame+8),==,result);
  g_assert_cmpuint(luma_wire_get(frame+12),==,len);
  if(len)g_assert_cmpmem(frame+LUMA_APDU_HEADER,len,data,len);
}

int main(void){
  static const guint8 aid[]={0xa0,0x00,0x00,0x05,0x59},apdu[]={0x81,0xe2,0x91,0x00,0x03,0xbf,0x2d,0x00};
  static const guint8 channel[]={2},sw[]={0x90,0x00};
  int sv[2];
  g_assert_cmpint(socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,sv),==,0);
  lpac=sv[0];
  g_autoptr(GSubprocessLauncher) launch=g_subprocess_launcher_new(G_SUBPROCESS_FLAGS_STDIN_PIPE|G_SUBPROCESS_FLAGS_STDOUT_PIPE);
  g_subprocess_launcher_take_fd(launch,sv[1],3);
  g_autoptr(GSubprocess) relay=g_subprocess_launcher_spawn(launch,NULL,SIT_RELAY,"relay",NULL);
  g_assert_nonnull(relay);
  g_clear_object(&launch);  /* it holds the relay's end: a relay that dies must end recv() */
  json_in=g_data_input_stream_new(g_subprocess_get_stdout_pipe(relay));
  json_out=g_subprocess_get_stdin_pipe(relay);

  request(1,LUMA_CONNECT,NULL,0);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"connect\",\"param\":null}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":0}}");
  expect_reply(1,0,NULL,0);
  request(2,LUMA_OPEN,aid,sizeof aid);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"logic_channel_open\",\"param\":\"a000000559\"}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":2}}");
  expect_reply(2,0,channel,1);
  request(3,LUMA_TRANSMIT,apdu,sizeof apdu);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"transmit\",\"param\":\"81e2910003bf2d00\"}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":0,\"data\":\"9000\"}}");
  expect_reply(3,0,sw,2);
  request(4,LUMA_TRANSMIT,apdu,sizeof apdu);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"transmit\",\"param\":\"81e2910003bf2d00\"}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":-1}}");
  expect_reply(4,1,NULL,0);
  request(5,LUMA_CLOSE,channel,1);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"logic_channel_close\",\"param\":\"02\"}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":0}}");
  expect_reply(5,0,NULL,0);
  request(6,LUMA_DISCONNECT,NULL,0);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"disconnect\",\"param\":null}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":0}}");
  expect_reply(6,0,NULL,0);
  /* An owner channel outside 1..3 is refused, never forwarded to lpac. */
  request(7,LUMA_OPEN,aid,sizeof aid);
  expect_json("{\"type\":\"apdu\",\"payload\":{\"func\":\"logic_channel_open\",\"param\":\"a000000559\"}}","{\"type\":\"apdu\",\"payload\":{\"ecode\":4}}");
  expect_reply(7,1,NULL,0);
  /* lpac exit: the relay ends cleanly so sit-lpa closes its channel. */
  close(lpac);
  g_assert_true(g_subprocess_wait(relay,NULL,NULL));
  g_assert_true(g_subprocess_get_if_exited(relay));
  g_assert_cmpint(g_subprocess_get_exit_status(relay),==,0);
  g_object_unref(json_in);
  return 0;
}
