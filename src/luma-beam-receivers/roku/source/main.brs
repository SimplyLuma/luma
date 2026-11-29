' SPDX-License-Identifier: MPL-2.0
' Luma Beam for Roku. Roku has no WebRTC, so the Luma sender's Roku route launches this
' channel over ECP with an HLS URL from luma-beam-web (--hls):
'   POST http://ROKU:8060/launch/<channel>?u=<HLS URL>&r=<remote URL>&n=<sender name>
' and while it runs, the same parameters through POST /input?... (roInputEvent).
sub Main(args as Dynamic)
    screen = CreateObject("roSGScreen")
    port = CreateObject("roMessagePort")
    screen.SetMessagePort(port)
    input = CreateObject("roInput")
    input.SetMessagePort(port)
    scene = screen.CreateScene("BeamScene")
    screen.Show()
    scene.launch = LaunchParams(args)
    while true
        msg = Wait(0, port)
        kind = Type(msg)
        if kind = "roSGScreenEvent"
            if msg.IsScreenClosed() then return
        else if kind = "roInputEvent"
            info = msg.GetInfo()
            if info <> invalid then scene.launch = LaunchParams(info)
        end if
    end while
end sub

function LaunchParams(args as Dynamic) as Object
    params = { url: "", remote: "", name: "" }
    if args = invalid then return params
    if args.u <> invalid then params.url = args.u
    if args.r <> invalid then params.remote = args.r
    if args.n <> invalid then params.name = args.n
    return params
end function
