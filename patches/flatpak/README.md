# flatpak

Fedora's flatpak, rebuilt by `scripts/packages/build-flatpak.sh` from the SRPM
pinned in `config/desktop/inputs.env` (desktop-components group `flatpak`,
both architectures). The Depot tools and signer containers install it
(`scripts/depot/tools-container.sh`); the OS image keeps Fedora's flatpak,
because client-side pruning (`flatpak uninstall --unused`, `flatpak repair`,
the system helper) uses libostree's `ostree_repo_prune()` and is not affected.

- `0001-prune-Fix-object-equality-check-comparing-a-to-itself.patch`:
  backport of upstream e12088103aeb (flatpak/flatpak#6722, in 1.19.0; not in
  1.18.x, 1.16.x or 1.14.x). `flatpak build-update-repo --prune`
  (`flatpak_repo_prune()`, `common/flatpak-prune.c`) collects each kept
  commit's objects with `ostree_repo_traverse_commit_union()` into a hash table
  whose `_ostree_object_name_equal()` built both sides from its first argument,
  so it returned TRUE for any two names with the same 32-bit
  `_ostree_object_name_hash()`. On such a collision `g_hash_table_add()`
  replaced the first file or dirmeta object with the second, and a dirtree
  was skipped with every object reachable only through it (the traversal
  recurses only when the lookup finds nothing). The shortened set was cached in
  `objects/xx/<commit>.commitmeta2` (`xa.reachable`), and that prune and every
  later one deleted the dropped object while the commit still referenced it.
  A commit of n objects has about n²/2³³ colliding pairs (0.5 for 67,000
  objects). It deleted `/files/bin/gtk4-print-editor` from the live x86_64
  `org.projectluma.Sdk//44` on 2026-11-29. Caches written by an unpatched
  prune stay short after this fix; check them against
  `ostree_repo_traverse_commit()` and rewrite them, or delete them so the next
  prune recomputes them. Drop when the SRPM is 1.19.0 or later.
- `0002-tests-Test-prune-with-colliding-object-name-hashes.patch`: unit test
  (`tests/test-prune-reachable.c`) with two file contents whose OSTree
  checksums collide in `_ostree_object_name_hash()`: the hash table keeps both
  names, and `flatpak_repo_prune()` deletes neither on two successive runs.
  It fails on unpatched 1.18.4. Proposed upstream.
- `luma-test-prune-collision.sh`: the same collision end to end, an
  archive repository with `ostree commit` and `flatpak build-update-repo
  --prune`, then `ostree fsck`. `%check` runs it on the build tree and
  `build-flatpak.sh` on the packaged binary.
