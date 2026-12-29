`installers.tsv.xz`: the newest version of each program in
[winget-pkgs](https://github.com/microsoft/winget-pkgs) (MIT License, Copyright (c) Microsoft Corporation):
names, makers, where their terms are, the kind of installer, its quiet switches and the first half of its
fingerprints. Facts only. Renew it, about ten minutes:

    scripts/packages/build-relay-known.py list src/luma-relay/known/installers.tsv.xz
