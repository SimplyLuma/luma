# SPDX-License-Identifier: Apache-2.0
foreach t : ['geometry', 'keys', 'clipfmt', 'pipeline']
  test('remote-view-' + t,
    executable('test-' + t, 'test-' + t + '.c',
      dependencies: luma_hop_remote_view_dep),
    suite: 'remote-view')
endforeach

# Live: a real gnome-remote-desktop host in this machine/container (skips when grd, mutter or Xvfb are missing).
test_live = executable('test-live', 'live/test-live.c', dependencies: luma_hop_remote_view_dep)
foreach mode : ['headless', 'mirror']
  test('remote-view-live-' + mode, find_program('live/run-grd.sh'),
    args: [test_live, mode],
    suite: 'remote-view-live',
    timeout: 300,
    is_parallel: false)
endforeach
# HiDPI: the display-control request is in device pixels with the desktop scale factor
test('remote-view-live-headless-scale2', find_program('live/run-grd.sh'),
  args: [test_live, 'headless'], env: ['GDK_SCALE=2'],
  suite: 'remote-view-live', timeout: 300, is_parallel: false)
