' SPDX-License-Identifier: MPL-2.0
sub init()
    m.video = m.top.FindNode("video")
    m.message = m.top.FindNode("message")
    m.video.ObserveField("state", "onVideoState")
    m.remoteUrl = ""
    m.senderName = "your Luma device"
    m.top.SetFocus(true)
end sub

sub onLaunch()
    params = m.top.launch
    if params = invalid or not IsLanUrl(params.url) then
        m.message.text = "Open Beam on your Luma device and choose this Roku."
        return
    end if
    if params.name <> invalid and params.name <> "" then m.senderName = params.name
    m.remoteUrl = ""
    if IsLanUrl(params.remote) then m.remoteUrl = params.remote
    content = CreateObject("roSGNode", "ContentNode")
    content.url = params.url
    content.streamFormat = "hls"
    content.live = true
    content.title = "Beam"
    m.video.content = content
    m.video.visible = true
    m.message.text = "Connecting to " + m.senderName + "…"
    m.video.control = "play"
end sub

sub onVideoState()
    state = m.video.state
    if state = "playing" then
        m.message.visible = false
    else if state = "error" or state = "finished" then
        m.video.visible = false
        m.message.visible = true
        m.message.text = "Beam from " + m.senderName + " ended."
    else if state = "buffering" then
        m.message.visible = true
        m.message.text = "Connecting to " + m.senderName + "…"
    end if
end sub

' Remote keys go back to the sender when it allows input (luma-beam-web /beam/remote).
function onKeyEvent(key as String, press as Boolean) as Boolean
    if not press then return false
    names = { up: "up", down: "down", left: "left", right: "right", OK: "select", back: "back",
              play: "play-pause", rewind: "rewind", fastforward: "fast-forward", options: "menu" }
    if m.remoteUrl <> "" and names.DoesExist(key) then
        task = CreateObject("roSGNode", "RemoteTask")
        task.url = m.remoteUrl
        task.key = names[key]
        task.control = "run"
    end if
    if key = "back" then
        m.video.control = "stop"
        return false ' leave the channel
    end if
    return true
end function
