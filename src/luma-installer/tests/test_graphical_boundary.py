import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from luma_installer.launcher import _BusBoundary, _launch_appimage, _launch_deb


def filtered(runtime):
    # What _start_bus_proxy hands back: the application's filtered view of
    # the accessibility bus, never the bus itself.
    socket=runtime/'luma-installer-bus/fixture.a11y'
    socket.parent.mkdir(parents=True,exist_ok=True)
    socket.touch()
    return _BusBoundary(MagicMock(),[],accessibility=socket),None

class GraphicalBoundary(unittest.TestCase):
    def test_confined_domain_and_private_home(self):
        with tempfile.TemporaryDirectory() as d, patch('pathlib.Path.home',return_value=Path(d)), patch.dict(os.environ,{'XDG_RUNTIME_DIR':str(Path(d)/'run')},clear=True), patch('luma_installer.launcher._start_bus_proxy',return_value=filtered(Path(d)/'run')), patch('luma_installer.launcher.launch_guard.run',return_value=(0,1.0,[])) as run, patch('luma_installer.launcher._person_folders',return_value=[Path(d).resolve()/'Documents']), patch('luma_installer.sandbox_permissions.model',return_value=None):
            # No permission store here: a capsule gets the folders it always had (sandbox_permissions).
            runtime=Path(d)/'run'
            (runtime/'at-spi').mkdir(parents=True)
            (runtime/'at-spi/bus').touch()
            for name in ('pipewire-0','pipewire-0-manager','pipewire-0-application'):
                (runtime/name).touch()
            self.assertEqual(_launch_deb({'sha256':'fixture','image':'localhost/fixture','command':'fixture'}),0)
            args=run.call_args.args[0]
            # X: no cookie, and nothing of the session's X sockets.
            self.assertFalse(any('XAUTHORITY' in a or a.startswith('/tmp/.X11-unix:') or a.startswith('DISPLAY=:0') for a in args))
            # Sound: the socket the session keeps for applications, never its own.
            self.assertIn(f'{runtime}/pipewire-0-application:/run/user/{os.getuid()}/pipewire-0:rw',args)
            self.assertFalse(any(a.startswith((f'{runtime}/pipewire-0:',f'{runtime}/pipewire-0-manager:')) for a in args))
            self.assertIn('label=type:luma_application.process',args)
            self.assertTrue(any(a.startswith('label=level:s0:c') for a in args))
            self.assertIn('unmask=/proc/*',args)
            self.assertIn('--userns=keep-id',args)
            self.assertNotIn('--privileged',args)
            self.assertNotIn('label=disable',args)
            # Desktop OAuth callbacks must share the browser's loopback namespace.
            self.assertIn('--network=host',args)
            home=Path(d).resolve()
            # The private home sits at the real home path so file-chooser paths
            # resolve inside; only the person's folders are shared, never home.
            self.assertIn(f'{home}/.local/share/luma/installer/data/fixture:{home}:rw,Z',args)
            self.assertTrue(any('/installer/data/fixture:/home/luma:rw' in a for a in args))
            self.assertIn(f'HOME={home}',args)
            self.assertIn(f'{home}/Documents:{home}/Documents:rw',args)
            self.assertFalse(any(a.startswith(f'{home}:') for a in args))
            self.assertFalse(any('/run/dbus/system_bus_socket' in a for a in args))
            # The accessibility bus is in the capsule: an application must not
            # start by reporting that this desktop has no accessibility.
            # It is the filtered bus: its own tree, nobody else's.
            self.assertIn(f'{runtime}/luma-installer-bus/fixture.a11y:/run/user/{os.getuid()}/at-spi/bus:rw',args)
            self.assertIn(f'AT_SPI_BUS_ADDRESS=unix:path=/run/user/{os.getuid()}/at-spi/bus',args)
            self.assertFalse(any(a.startswith(f'{runtime}/at-spi/bus:') for a in args))

    def test_capsule_gets_its_folder_view_and_never_the_document_portal(self):
        # The document portal's FUSE mount refuses podman's user namespace: binding it into a
        # capsule made crun fail every start ("cannot stat /proc/self/fd/N", status 126).
        from luma_installer import sandbox_permissions
        with tempfile.TemporaryDirectory() as d, patch('pathlib.Path.home',return_value=Path(d)), patch.dict(os.environ,{'XDG_RUNTIME_DIR':str(Path(d)/'run')},clear=True), patch('luma_installer.launcher._start_bus_proxy',return_value=filtered(Path(d)/'run')), patch('luma_installer.launcher.launch_guard.run',return_value=(0,1.0,[])) as run:
            runtime=Path(d)/'run'
            (runtime/'doc/by-app/org.projectluma.Installed.fixture').mkdir(parents=True)
            for name in ('pipewire-0','pipewire-0-application'):
                (runtime/name).touch()
            home=Path(d).resolve()
            view=runtime/'luma-permissions/views/app/1/Music'
            access=sandbox_permissions.Access('org.projectluma.Installed.fixture',binds=[(str(view),str(home/'Music'))])
            view_handle=access.view=MagicMock()
            with patch('luma_installer.sandbox_permissions.for_start',return_value=access):
                self.assertEqual(_launch_deb({'sha256':'fixture','application_id':'fixture','image':'localhost/fixture','command':'fixture'}),0)
            args=run.call_args.args[0]
            self.assertIn(f'{view}:{home}/Music:rslave',args)
            self.assertFalse(any('/doc' in a for a in args))
            view_handle.close.assert_called_once()

    def test_sandboxed_application_gets_the_accessibility_bus_and_desktop_settings(self):
        with tempfile.TemporaryDirectory() as d:
            home,runtime=Path(d)/'home',Path(d)/'run'
            for relative in ('at-spi','pulse'):
                (runtime/relative).mkdir(parents=True)
            (runtime/'at-spi/bus').touch()
            (runtime/'pipewire-0').touch()
            capsule_runtime=Path(f'/run/user/{os.getuid()}')
            with patch('pathlib.Path.home',return_value=home), \
                 patch.dict(os.environ,{'XDG_RUNTIME_DIR':str(runtime)},clear=True), \
                 patch('luma_installer.launcher._start_bus_proxy',return_value=filtered(runtime)), \
                 patch('luma_installer.launcher.launch_guard.run',return_value=(0,1.0,[])) as run, \
                 patch('luma_installer.launcher._person_folders',return_value=[]):
                home.mkdir()
                self.assertEqual(_launch_appimage({'sha256':'fixture','format':'appimage',
                                                   'root':str(Path(d)/'AppDir'),'command':'/app/AppRun'}),0)
                args=run.call_args.args[0]
                # The bus lives at the address a toolkit reads from the session
                # bus, and its directory exists before the bind.
                self.assertIn(str(capsule_runtime/'at-spi'),args)
                # Every spelling of the home folder is the same folder, with the person's folders in it.
                inside=home.resolve()
                self.assertEqual([args[i:i+3] for i,a in enumerate(args) if a=='--symlink' and '/home/' in args[i+2]],
                                 [['--symlink',str(inside),f'/home/{inside.name}'],['--symlink',str(inside),'/home/luma']])
                # A session without the application socket shares no PipeWire socket.
                self.assertNotIn(str(runtime/'pipewire-0'),args)
                proxied=str(runtime/'luma-installer-bus/fixture.a11y')
                self.assertEqual(args[args.index(proxied)-1],'--ro-bind')
                self.assertEqual(args[args.index(proxied)+1],str(capsule_runtime/'at-spi/bus'))
                self.assertNotIn(str(runtime/'at-spi/bus'),args)
                self.assertEqual(run.call_args.kwargs['env']['AT_SPI_BUS_ADDRESS'],
                                 f"unix:path={capsule_runtime/'at-spi/bus'}")
                # An application inside the sandbox reads the desktop's font,
                # text scale and theme through the portal, as a packaged one does.
                self.assertEqual(run.call_args.kwargs['env']['GTK_USE_PORTAL'],'1')

if __name__=='__main__': unittest.main()
