# SPDX-License-Identifier: Apache-2.0
foreach t : ['geometry', 'keys', 'clipfmt']
  test('remote-view-' + t,
    executable('test-' + t, 'test-' + t + '.c',
      dependencies: luma_hop_remote_view_dep),
    suite: 'remote-view')
endforeach
