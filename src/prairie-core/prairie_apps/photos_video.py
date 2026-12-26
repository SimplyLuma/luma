# SPDX-License-Identifier: Apache-2.0
"""One local video over Photos' window: the picture on black, the kit's transport under it.

Nothing is imported and nothing plays before Play is pressed. A file that can't be played says so.
"""
from __future__ import annotations

from pathlib import Path

import gi
gi.require_version('Gtk','4.0')
gi.require_version('Adw','1')
from gi.repository import Adw,GLib,Gtk,Pango
import luma_appkit as kit
from luma_appkit import BarAction,MediaTransport,apply_type,lumaui_tokens
from luma_appkit.action_center import make_control

OPEN_SECONDS=15
STEP_SECONDS=5
GONE="This video isn't there any more"
BROKEN="This video can't be played"
FORMAT="This kind of video can't be played here"


def problem(path:Path)->str:
    """Why this file is no video to play, or ''. Reads at most its first bytes.

    A player goes by content, not by name: a text file called .mp4 could be a playlist that
    sends it to the network. Every video format has control bytes at its start, no text has."""
    try:
        if not path.is_file():return GONE  # a pipe or device would block when opened
        with path.open('rb') as stream:head=stream.read(64)
    except OSError:
        return BROKEN if path.exists() else GONE
    return '' if any(byte<9 for byte in head) else BROKEN


class Player:
    """GStreamer's playbin with GTK's picture. Gtk.MediaFile is not used: closing a video that has
    played crashes it now and then (GstPlay ends in its own thread). Here stop() has ended all of it."""
    def __init__(self,path,*,on_change,on_error):
        gi.require_version('Gst','1.0')
        from gi.repository import Gst
        self.Gst=Gst
        if not Gst.is_initialized():Gst.init(None)
        self.on_change,self.on_error=on_change,on_error
        self.playing=False
        self.duration=self.position=0.0
        self.ended=self.busy=False
        self.wanted=None
        self.ticker=0
        self.opening=0
        self.bin=Gst.ElementFactory.make('playbin',None)
        sink=Gst.ElementFactory.make('gtk4paintablesink',None)
        if self.bin is None or sink is None:raise RuntimeError('GStreamer has no player')
        self.paintable=sink.get_property('paintable')
        self.bin.set_property('video-sink',sink)
        self.bin.set_property('uri',path.as_uri())
        self.bus=self.bin.get_bus()
        self.bus.add_signal_watch()
        self.handler=self.bus.connect('message',self._message)
        self.bin.set_state(Gst.State.PAUSED)  # the first picture; what goes wrong arrives as a message
        # With some damaged files GStreamer waits for ever and says nothing.
        self.opening=GLib.timeout_add_seconds(OPEN_SECONDS,self._never_opened)

    def _never_opened(self):
        self.opening=0
        self.on_error(BROKEN)
        return GLib.SOURCE_REMOVE

    def _opened(self):
        if self.opening:GLib.source_remove(self.opening)
        self.opening=0

    def _message(self,_bus,message):
        Gst=self.Gst
        if self.bin is None:return
        if message.type==Gst.MessageType.ERROR:
            error,_debug=message.parse_error()
            unknown=(error.matches(Gst.CoreError.quark(),Gst.CoreError.MISSING_PLUGIN)
                     or error.matches(Gst.StreamError.quark(),Gst.StreamError.CODEC_NOT_FOUND))
            self.on_error(FORMAT if unknown else BROKEN)
            return
        if message.type==Gst.MessageType.ELEMENT:
            # Without this a film whose sound can be played, but not its picture, stays black.
            about=message.get_structure()
            if about and about.get_name()=='missing-plugin' and 'video/' in about.to_string():
                self.on_error(FORMAT)
                return
        if message.type==Gst.MessageType.EOS:
            self.ended=True
            self.bin.set_state(Gst.State.PAUSED)
            self._tick(False)
        elif message.type==Gst.MessageType.ASYNC_DONE:
            self._opened()
            self.busy=False
            if self.wanted is not None:self.seek(self.wanted)
        elif message.type!=Gst.MessageType.DURATION_CHANGED:
            return
        self._where()

    def _where(self):
        known,length=self.bin.query_duration(self.Gst.Format.TIME)
        if known and length>0:self.duration=length/self.Gst.SECOND
        known,now=self.bin.query_position(self.Gst.Format.TIME)
        if known and not self.busy:self.position=now/self.Gst.SECOND
        self.on_change()
        return GLib.SOURCE_CONTINUE

    def _tick(self,playing):
        self.playing=playing
        if self.ticker:GLib.source_remove(self.ticker)
        self.ticker=GLib.timeout_add(100,self._where) if playing else 0

    def play(self,playing):
        if playing and self.ended:self.seek(0)
        self.bin.set_state(self.Gst.State.PLAYING if playing else self.Gst.State.PAUSED)
        self._tick(playing)
        self.on_change()

    def seek(self,seconds):
        """The last place asked for wins; a scrub does not queue up every place it passed."""
        self.position=seconds
        if self.busy:
            self.wanted=seconds
            return
        self.wanted=None
        self.ended=False
        self.busy=self.bin.seek_simple(self.Gst.Format.TIME,self.Gst.SeekFlags.FLUSH|self.Gst.SeekFlags.ACCURATE,
                                       int(seconds*self.Gst.SECOND))

    def set_volume(self,value):
        self.bin.set_property('volume',value)

    def stop(self):
        player,self.bin=self.bin,None
        if player is None:return
        self._opened()
        self._tick(False)
        self.bus.disconnect(self.handler)
        self.bus.remove_signal_watch()
        player.set_state(self.Gst.State.NULL)


class VideoDialog(Adw.Dialog):
    def __init__(self,path:Path):
        super().__init__(title=path.name,content_width=880,content_height=600,width_request=300,height_request=200)
        self.path=path
        self.player=None
        self.playing=False
        self.application=None
        self.cookie=0
        stage=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stage.add_css_class('ph-video')
        head=Gtk.Box(spacing=12)
        head.set_margin_start(20);head.set_margin_end(12);head.set_margin_top(10);head.set_margin_bottom(10)
        name=apply_type(Gtk.Label(label=path.name,xalign=0,hexpand=True,ellipsize=Pango.EllipsizeMode.MIDDLE),'body',weight=600)
        name.add_css_class('ph-memory-ink')
        head.append(name)
        self.close_button=make_control(BarAction('x',tooltip='Close',on_activate=self.close))
        self.close_button.set_name('ph-video-close')
        head.append(self.close_button)
        kit.media_context(head)
        stage.append(head)
        self.picture=Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN,can_shrink=True,hexpand=True,vexpand=True)
        self.message=apply_type(Gtk.Label(wrap=True,justify=Gtk.Justification.CENTER,halign=Gtk.Align.CENTER,
                                          valign=Gtk.Align.CENTER,visible=False),'body',weight=600)
        self.message.add_css_class('ph-memory-ink')
        self.message.set_margin_start(24);self.message.set_margin_end(24)
        screen=Gtk.Overlay(child=self.picture)
        screen.add_overlay(self.message)
        stage.append(screen)
        self.transport=MediaTransport('deck',volume=1.0,label='Video',on_play=self._play,on_seek=self._seek,
                                      on_step=self._step,on_volume=self._volume)
        for key in ('previous','next'):self.transport.key(key).set_visible(False)
        self.transport.set_hexpand(True)
        row=Gtk.Box(spacing=12,hexpand=True)
        row.set_margin_start(20);row.set_margin_end(20);row.set_margin_top(12);row.set_margin_bottom(14)
        row.append(self.transport)
        volume=self.transport.volume_control
        volume.set_valign(Gtk.Align.END)
        row.append(volume)
        # A phone has keys for the volume and needs the width for the time.
        narrow=Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f'max-width: {lumaui_tokens.PHONE_MAX_WIDTH}px'))
        narrow.add_setter(volume,'visible',False)
        self.add_breakpoint(narrow)
        self.foot=Gtk.Box()
        self.foot.add_css_class('ph-video-foot')
        self.foot.append(row)
        stage.append(self.foot)
        self.transport.attach_shortcuts(stage)
        tap=Gtk.GestureClick()
        tap.connect('released',lambda *_:self.transport.toggle_play() if self.player else None)
        self.picture.add_controller(tap)
        self.set_child(stage)
        self.connect('closed',lambda *_:self.stop())
        self.set_focus(self.transport.play_key)
        why=problem(path)
        if why:self._failed(why)
        else:self._open()

    def _open(self):
        try:
            self.player=Player(self.path,on_change=self._changed,on_error=self._failed)
        except RuntimeError:
            self._failed(BROKEN)
            return
        self.picture.set_paintable(self.player.paintable)
        self._changed()

    # ── The player says where it is ──
    def _changed(self):
        player=self.player
        if player is None:return
        self.transport.set_duration(player.duration)
        self.transport.scrub.set_sensitive(player.duration>0)
        self.transport.set_position(player.position)
        if self.playing!=player.playing:
            self.playing=player.playing
            self.transport.set_playing(player.playing)
            self._keep_awake(player.playing)

    def _keep_awake(self,playing):
        if self.cookie:self.application.uninhibit(self.cookie)
        self.cookie=0
        window=self.get_root()
        self.application=window.get_application() if isinstance(window,Gtk.Window) else None
        if playing and self.application:
            self.cookie=self.application.inhibit(window,Gtk.ApplicationInhibitFlags.IDLE,'A video is playing')

    def _failed(self,why):
        self.stop()
        self.message.set_label(why)
        self.message.set_visible(True)
        self.foot.set_visible(False)
        self.set_focus(self.close_button)

    # ── The person says where to go ──
    def _play(self,playing):
        if self.player:self.player.play(playing)

    def _seek(self,seconds):
        if self.player:self.player.seek(seconds)

    def _step(self,direction):
        seconds=max(0,min(self.transport.duration,self.transport.position+direction*STEP_SECONDS))
        self.transport.set_position(seconds)
        self._seek(seconds)

    def _volume(self,value):
        if self.player:self.player.set_volume(value)

    def stop(self):
        """Ends sound and picture at once and lets go of the file."""
        player,self.player=self.player,None
        if player:
            self.picture.set_paintable(None)
            player.stop()
        self._keep_awake(False)
