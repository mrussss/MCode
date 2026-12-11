"""发现技能元数据，并在宿主显式激活时加载正文。"""

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import BinaryIO, Literal

import yaml

type SkillSource = Literal["user", "workspace"]

_HEADER_LIMIT = 16 * 1024


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    path: Path
    source: SkillSource


@contextmanager
def _open_skill(path: Path) -> Iterator[BinaryIO]:
    with ExitStack() as stack:
        root = path.parent.parent
        if os.name == "posix" and os.open in os.supports_dir_fd:
            directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            parent_fd = os.open(root.parent, directory_flags)
            stack.callback(os.close, parent_fd)
            root_fd = os.open(root.name, directory_flags, dir_fd=parent_fd)
            stack.callback(os.close, root_fd)
            child_fd = os.open(path.parent.name, directory_flags, dir_fd=root_fd)
            stack.callback(os.close, child_fd)
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=child_fd)
            file = stack.enter_context(os.fdopen(fd, "rb"))
        else:
            locations = (root.parent, root, path.parent, path)
            if any(item.is_symlink() or item.is_junction() for item in locations) or not path.is_file():
                raise OSError("Expected a regular skill file under its configured root")
            file = stack.enter_context(path.open("rb"))
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError("Expected a regular skill file")
        yield file


def _metadata(file: BinaryIO) -> tuple[str, str, int]:
    first = file.readline(_HEADER_LIMIT + 1)
    if first.decode("utf-8-sig").rstrip("\r\n") != "---":
        raise ValueError("Missing YAML frontmatter")
    consumed = len(first)
    header = []
    while consumed < _HEADER_LIMIT:
        line = file.readline(_HEADER_LIMIT - consumed + 1)
        consumed += len(line)
        if not line or consumed > _HEADER_LIMIT:
            break
        if line.rstrip(b"\r\n") == b"---":
            fields = yaml.safe_load(b"".join(header).decode("utf-8"))
            if not isinstance(fields, dict):
                raise ValueError("Expected YAML frontmatter fields")
            name, description = fields.get("name"), fields.get("description")
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(description, str)
                or not description.strip()
            ):
                raise ValueError("Skill requires a nonempty name and description")
            return name.strip(), description.strip(), consumed
        header.append(line)
    raise ValueError("YAML frontmatter is incomplete or exceeds the size limit")


class SkillManager:
    def __init__(self, user_root: Path, workspace_root: Path, *, max_bytes: int = 256 * 1024) -> None:
        if max_bytes <= 0:
            raise ValueError("Expected a positive skill file limit")
        self._roots: tuple[tuple[SkillSource, Path], ...] = (
            ("user", Path(user_root).expanduser().absolute()),
            ("workspace", Path(workspace_root).expanduser().absolute()),
        )
        self._max_bytes = max_bytes
        self._skills: dict[str, Skill] = {}
        self.diagnostics: list[str] = []

    def discover(self) -> None:
        self._skills.clear()
        self.diagnostics.clear()
        for source, root in self._roots:
            try:
                if not all(
                    stat.S_ISDIR(path.lstat().st_mode) and not path.is_junction() for path in (root.parent, root)
                ):
                    raise OSError("Expected a real skill root directory")
                with os.scandir(root) as directory:
                    children = sorted(entry.name for entry in directory if entry.is_dir(follow_symlinks=False))
            except FileNotFoundError:
                continue
            except OSError as error:
                self.diagnostics.append(f"{root}: {error}")
                continue
            for child in children:
                path = root / child / "SKILL.md"
                try:
                    with _open_skill(path) as file:
                        name, description, _ = _metadata(file)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
                    self.diagnostics.append(f"{path}: {error}")
                    continue
                if name in self._skills:
                    self.diagnostics.append(f"{path}: duplicate skill {name!r}; kept {self._skills[name].path}")
                    continue
                self._skills[name] = Skill(name, description, path, source)

    def list(self) -> list[Skill]:
        return list(self._skills.values())

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def load(self, name: str) -> str:
        skill = self.get(name)
        if skill is None:
            raise KeyError(f"Unknown skill: {name}")
        try:
            with _open_skill(skill.path) as file:
                current_name, _, consumed = _metadata(file)
                if current_name != name:
                    raise ValueError("Skill name changed; discover the skill roots again")
                remaining = self._max_bytes - consumed
                if remaining < 0:
                    raise ValueError("Skill exceeds the size limit")
                body = file.read(remaining + 1)
                if len(body) > remaining:
                    raise ValueError("Skill exceeds the size limit")
                return body.decode("utf-8")
        except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
            raise ValueError(f"Could not load skill {name!r}: {error}") from error

    def format_prompt(self, *, max_bytes: int | None = None) -> str:
        if not self._skills:
            return ""
        opening, closing = "<available_skills>", "</available_skills>"
        marker = "<!-- Additional skills omitted from the prompt. -->"
        remaining = None if max_bytes is None else max_bytes - len(opening) - len(closing) - len(marker) - 3
        if remaining is not None and remaining < 0:
            return ""
        lines = [opening]
        for skill in self._skills.values():
            line = (
                f"  <skill><name>{escape(skill.name)}</name><description>{escape(skill.description)}</description>"
                f"<location>{escape(str(skill.path))}</location></skill>"
            )
            if remaining is not None:
                remaining -= len(line.encode("utf-8")) + 1
                if remaining < 0:
                    lines.append(marker)
                    break
            lines.append(line)
        return "\n".join([*lines, closing])
