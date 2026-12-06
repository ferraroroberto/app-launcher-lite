"""The Team OS jail, extended to follow the links an engine keeps to its pack's skills.

``team_os_dir`` is the engine root. A skill it lists is often a link (a symlink
or an NTFS junction) from ``<engine>/.github/skills/<id>`` to a folder in a
separate pack, and the engine's ``identity/`` can be one too. The vendored
:class:`SkillRepo` jails every page path to the engine and so refuses a file
behind such a link; this subclass lets a path that names a link directly under
the engine's skills folder (or ``identity``) resolve into that link's target,
and nowhere else: the jail for it is the target folder itself, so ``..``, an
absolute path or a link inside the target that leaves it still resolve to
``None``. The owner places the links in their own checkout, which is why a
target needs no marker file. ``src/skill_repo`` itself stays byte-identical to
app-launcher's copy.
"""

from __future__ import annotations

from functools import cached_property
from pathlib import Path, PurePath, PureWindowsPath
from typing import List, Optional, Tuple

from src.skill_repo.links import is_link
from src.skill_repo.roots import IDENTITY_DIR, SkillRepo, resolved, within

_Link = Tuple[Tuple[str, ...], Path]


class LinkedSkillRepo(SkillRepo):
    """:class:`SkillRepo` whose jail also reaches through the engine's skill and identity links."""

    @cached_property
    def _links(self) -> List[_Link]:
        """``(page-path prefix, real target)`` per link under the engine, read once per repo."""
        engine = resolved(self.engine)
        if engine is None:
            return []
        out: List[_Link] = []
        for sub in self.skill_subdirs:
            folder = engine.joinpath(*sub)
            try:
                children = sorted(folder.iterdir()) if folder.is_dir() else []
            except OSError:
                continue
            out.extend(self._linked((*sub, child.name), child) for child in children if is_link(child))
        identity = engine / IDENTITY_DIR
        if is_link(identity):
            out.append(self._linked((IDENTITY_DIR,), identity))
        return [link for link in out if link[1].is_dir()]

    @staticmethod
    def _linked(prefix: Tuple[str, ...], link: Path) -> _Link:
        return prefix, resolved(link) or link

    def identity_root(self) -> Optional[Path]:
        """The real ``identity/`` folder: the vendored one, else the engine's link target."""
        home = self.identity_home()
        if home is not None:
            return home
        return next((target for prefix, target in self._links if prefix == (IDENTITY_DIR,)), None)

    def resolve(self, rel: str) -> Optional[Path]:
        found = super().resolve(rel)
        if found is not None or not rel:
            return found
        flat = rel.replace("\\", "/")
        pure = PurePath(flat)
        if (pure.is_absolute() or pure.drive or pure.root or PureWindowsPath(flat).drive
                or ".." in pure.parts):
            return None
        parts = pure.parts
        for prefix, target in self._links:
            # Case-folded like the vendored identity check: Windows opens ``Identity/`` as the same folder.
            if len(parts) >= len(prefix) and [p.lower() for p in parts[:len(prefix)]] == [p.lower() for p in prefix]:
                real = resolved(target.joinpath(*parts[len(prefix):]))
                return real if real is not None and within(real, target) else None
        return None

    def rel(self, path: Path) -> str:
        found = super().rel(path)
        if found:
            return found
        real = resolved(path)
        if real is None:
            return ""
        for prefix, target in self._links:
            if within(real, target):
                return str(Path(*prefix, real.relative_to(target)))
        return ""
