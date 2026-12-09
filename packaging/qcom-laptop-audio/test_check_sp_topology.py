# SPDX-License-Identifier: Apache-2.0
"""Negative tests for check-sp-topology.py on a real decoded topology.

  SP_DECODED=board.decoded.conf SP_UNPROTECTED=unprotected.decoded.conf \
  SP_BOARDS=boards.tsv SP_BOARD=NAME python3 -m unittest test_check_sp_topology

SP_UNPROTECTED is the same board built with the stock WSA playback subgraph
(no speaker protection): the check must refuse it."""
import copy
import importlib.machinery
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
_loader = importlib.machinery.SourceFileLoader("cspt", os.path.join(HERE, "check-sp-topology.py"))
_spec = importlib.util.spec_from_loader("cspt", _loader)
cspt = importlib.util.module_from_spec(_spec)
_loader.exec_module(cspt)


def load(path):
    with open(path, encoding="utf-8") as f:
        return cspt.parse(f.read())


class SpTopology(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cols = cspt.board_row(os.environ["SP_BOARDS"], os.environ["SP_BOARD"])
        cls.amps, cls.sp_map = int(cols[3]), cols[7]
        cls.base = load(os.environ["SP_DECODED"])

    def run_check(self, modules=None, caps=None, lines=None, speakers="validating", amps=None, sp_map=None):
        m, c, l = copy.deepcopy(self.base)
        return cspt.check(modules or m, caps or c, lines or l, speakers,
                          self.amps if amps is None else amps, sp_map or self.sp_map)

    def by_module(self, modules, module_id):
        return [i for i, m in modules.items() if m[cspt.TKN_MODULE_ID] == module_id]

    def test_board_passes(self):
        self.assertEqual(self.run_check(), [])

    def test_unprotected_topology_refused(self):
        modules, caps, lines = load(os.environ["SP_UNPROTECTED"])
        bad = cspt.check(modules, caps, lines, "validating", self.amps, self.sp_map)
        self.assertTrue(any("without speaker protection" in b for b in bad), bad)

    def test_sp_without_calibration_refused(self):
        m = copy.deepcopy(self.base[0])
        for i in self.by_module(m, cspt.MODULE_ID_SP):
            m[i][cspt.TKN_CAL_REQUIRED] = 0
        self.assertTrue(any("without speaker protection" in b for b in self.run_check(modules=m)))

    def test_bypass_link_refused(self):
        m = copy.deepcopy(self.base[0])
        sp = self.by_module(m, cspt.MODULE_ID_SP)[0]
        sink = m[sp][209]
        feeder = next(i for i, x in m.items() if x.get(209) == sp)
        m[feeder][209] = sink
        self.assertTrue(any("without speaker protection" in b for b in self.run_check(modules=m)))

    def test_second_entry_into_sink_refused(self):
        m = copy.deepcopy(self.base[0])
        sink = m[self.by_module(m, cspt.MODULE_ID_SP)[0]][209]
        m[0x7FFF] = {cspt.TKN_MODULE_ID: 0x0700101A, cspt.TKN_IID: 0x7FFF, 209: sink, "widget": "rogue"}
        self.assertTrue(any("rogue without speaker protection" in b for b in self.run_check(modules=m)))

    def vi(self, m):
        return m[self.by_module(m, cspt.MODULE_ID_SP_VI)[0]]

    def test_vi_link_checks(self):
        for token, value, text in ((cspt.TKN_CTRL_DST_IID, 0x1234, "0 VI modules"),
                                   (cspt.TKN_CTRL_INTENT, 0x08001537, "control link"),
                                   (cspt.TKN_CTRL_SRC_PORT, 0x80000001, "control link"),
                                   (cspt.TKN_SP_NUM_SPEAKERS, 2, "speakers"),
                                   (cspt.TKN_CAL_REQUIRED, 0, "calibration")):
            m = copy.deepcopy(self.base[0])
            self.vi(m)[token] = value
            bad = self.run_check(modules=m)
            self.assertTrue(any(text in b for b in bad), (token, bad))

    def test_vi_fed_by_wrong_source_refused(self):
        m = copy.deepcopy(self.base[0])
        src = next(i for i in self.by_module(m, cspt.MODULE_ID_CODEC_DMA_SOURCE)
                   if i in cspt.upstream(self.by_module(m, cspt.MODULE_ID_SP_VI)[0], cspt.edges(m)[1]))
        m[src][cspt.TKN_HW_IF_TYPE] = 3
        self.assertTrue(any("WSA codec DMA source" in b for b in self.run_check(modules=m)))

    def test_vi_tap_format_refused(self):
        for key, value in (("formats", "'S16_LE'"), ("channels_max", "2")):
            c = copy.deepcopy(self.base[1])
            c["MultiMedia8 Capture"][key] = value
            self.assertTrue(any("VI tap" in b for b in self.run_check(caps=c)), key)

    def test_no_tap_refused(self):
        lines = [x for x in self.base[2] if not x[0].endswith(" Mixer") or "WSA_CODEC_DMA_TX" not in x[1]]
        self.assertTrue(any("capture FEs" in b for b in self.run_check(lines=lines)))

    def test_sp_map_mismatch_refused(self):
        bad = self.run_check(sp_map=self.sp_map.replace("0x61b2", "0x61b3"))
        self.assertTrue(any("sp_map" in b for b in bad), bad)

    def test_off_board_with_protection_refused(self):
        self.assertTrue(self.run_check(speakers="off"))

    def test_amp_count_mismatch_refused(self):
        self.assertTrue(any("speakers" in b for b in self.run_check(amps=2)))


if __name__ == "__main__":
    unittest.main()
