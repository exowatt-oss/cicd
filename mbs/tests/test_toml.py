"""The 3.9/3.10 TOML fallback must agree with tomllib on Cargo manifests and lockfiles."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import os
import unittest

from mbs import tomlmini

import synth

SAMPLE = r'''
# comment
[package]
name = "x"   # trailing
version = "0.1.0"
edition.workspace = true
authors = ["a <a@b>", 'lit\no-escape']
description = """
multi \
  line "q" """
lit = \'\'\'raw
text\'\'\'

[dependencies]
serde = { version = "1.0", features = ["derive"], default-features = false }
neg = -3
flt = 1.5e3
hex = 0xff
yes = true

[[bin]]
name = "a"
path = "src/a.rs"

[[bin]]
name = "b"

[target.'cfg(unix)'.dependencies]
libc = "0.2"
"esc\"aped" = "\u00e9"
arr = [
  1,
  2, # c
]
'''.replace("\\'", "'")


class TomlTests(unittest.TestCase):
    def test_sample(self):
        d = tomlmini.loads(SAMPLE, force_fallback=True)
        self.assertEqual(d["package"]["edition"], {"workspace": True})
        self.assertEqual(d["package"]["description"], 'multi line "q" ')
        self.assertEqual(d["package"]["lit"], "raw\ntext")
        self.assertEqual(d["package"]["authors"][1], "lit\\no-escape")
        self.assertEqual(d["dependencies"]["serde"]["features"], ["derive"])
        self.assertEqual((d["dependencies"]["neg"], d["dependencies"]["hex"]), (-3, 255))
        self.assertEqual([b["name"] for b in d["bin"]], ["a", "b"])
        self.assertEqual(d["target"]["cfg(unix)"]["dependencies"]["esc\"aped"], "\u00e9")
        self.assertEqual(d["target"]["cfg(unix)"]["dependencies"]["arr"], [1, 2])
        try:
            import tomllib
        except ImportError:
            return
        self.assertEqual(d, tomllib.loads(SAMPLE))

    def test_synth_and_real_cargo_files(self):
        texts = [v.decode() for k, v in synth.FILES.items() if k.endswith((".toml", ".lock"))]
        for root in ("/home/farce/src/rr-attest/poc/bingo/backend", "/home/farce/src/mbs/refs/bingo/backend"):
            for rel in ("Cargo.toml", "Cargo.lock", "crates/bingo/Cargo.toml", "crates/bingo-core/Cargo.toml",
                        "rust-toolchain.toml", "clippy.toml", "rustfmt.toml"):
                p = os.path.join(root, rel)
                if os.path.exists(p):
                    with open(p) as f:
                        texts.append(f.read())
        try:
            import tomllib
        except ImportError:
            tomllib = None
        for t in texts:
            d = tomlmini.loads(t, force_fallback=True)
            if tomllib:
                self.assertEqual(d, tomllib.loads(t))


if __name__ == "__main__":
    unittest.main()
