# SPDX-License-Identifier: Apache-2.0
"""A handler passed through weakly() or kept() is called exactly as it was written."""
import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/luma-platform/appkit"))
from gi.repository import GObject  # noqa: E402
from luma_appkit import _weakly  # noqa: E402


class Owner(GObject.Object):
    def nothing(self): return ()
    def plain(self, a, b): return a, b
    def default(self, a, b=2): return a, b
    def rest(self, *rest): return rest
    def named(self, a, *, user): return a, user
    def named_default(self, a, *, user=False): return a, user
    def everything(self, a, *rest, user=False, **more): return a, rest, user, more


def calls(function):
    """Every way to call the function: each default left out and given, and each name given by name."""
    kinds = inspect.Parameter
    parameters = list(inspect.signature(function).parameters.values())
    found = [((), {})]
    for parameter in parameters:
        optional = parameter.default is not kinds.empty
        grown = []
        for args, named in found:
            if parameter.kind is kinds.VAR_POSITIONAL:
                grown += [(args, named), ((*args, "r1", "r2"), named)]
            elif parameter.kind is kinds.VAR_KEYWORD:
                grown += [(args, named), (args, {**named, "extra": "x"})]
            else:
                if optional:
                    grown.append((args, named))
                if parameter.kind is not kinds.KEYWORD_ONLY and not named:
                    grown.append(((*args, parameter.name), named))
                if not any(p.kind is kinds.VAR_POSITIONAL for p in parameters) or parameter.kind is kinds.KEYWORD_ONLY:
                    grown.append((args, {**named, parameter.name: parameter.name}))
        found = grown
    return found


class KeepsTheSignature(unittest.TestCase):
    METHODS = ("nothing", "plain", "default", "rest", "named", "named_default", "everything")

    def test_every_call_arrives_unchanged(self):
        owner = Owner()
        tried = 0
        for name in self.METHODS:
            method = getattr(owner, name)
            wrapped = {"weakly(method)": _weakly.weakly(method),
                       "weakly(owner, handler)": _weakly.weakly(owner, getattr(Owner, name)),
                       "kept": _weakly.kept(owner, method),
                       "method_ref": _weakly.method_ref(method)()}
            for args, named in calls(method):
                for how, handler in wrapped.items():
                    with self.subTest(method=name, how=how, args=args, named=named):
                        self.assertEqual(handler(*args, **named), method(*args, **named))
                        tried += 1
        self.assertGreater(tried, 60)

    def test_a_wrong_call_still_fails(self):
        owner = Owner()
        for handler in (_weakly.weakly(owner.named), _weakly.kept(owner, owner.named)):
            with self.assertRaises(TypeError):
                handler(1)
            with self.assertRaises(TypeError):
                handler(1, user=True, other=1)


if __name__ == "__main__":
    unittest.main()
