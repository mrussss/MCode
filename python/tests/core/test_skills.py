import asyncio
import json
import os
from io import StringIO

import pytest

import mcode.harness.rpc as rpc
from mcode.coding.skills import SkillManager
from mcode.session import SessionStore

from .test_harness_session import Provider, response


def write_skill(root, folder, *, name, description="Review carefully", body="PRIVATE_BODY"):
    directory = root / folder
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf-8")
    return path


def test_discovery_precedence_diagnostics_and_lazy_loading(tmp_path):
    user, workspace = tmp_path / "user", tmp_path / "workspace"
    base = write_skill(user, "review", name="review", description=">\n  review <changes>\n  carefully")
    write_skill(workspace, "duplicate", name="review", description="shadow")
    selected = write_skill(workspace, "build", name="build", body="workspace instructions")
    write_skill(workspace, "nested/inner", name="nested")
    write_skill(user, "missing-description", name="empty", description='""')
    write_skill(user, "broken-yaml", name="[unterminated")
    write_skill(user, "unsafe-constructor", name="!!python/object:example {}")
    invalid = write_skill(user, "invalid-body", name="lazy")
    invalid.write_bytes(invalid.read_bytes() + b"\xff")
    large = write_skill(workspace, "large", name="large", body="x" * 300)
    frontmatter = workspace / "large-header" / "SKILL.md"
    frontmatter.parent.mkdir()
    frontmatter.write_text("---\nname: large-header\ndescription: " + "x" * 17000 + "\n---\n")

    skills = SkillManager(user, workspace, max_bytes=180)
    skills.discover()
    assert {skill.name for skill in skills.list()} == {"review", "build", "lazy", "large"}
    assert skills.get("review").source == "user"
    assert skills.get("build").path == selected
    assert skills.load("review") == "PRIVATE_BODY"
    assert skills.load("build") == "workspace instructions"
    assert all(not hasattr(skill, "content") for skill in skills.list())
    prompt = skills.format_prompt()
    assert "review &lt;changes&gt; carefully" in prompt
    assert str(base) in prompt
    assert all(hidden not in prompt for hidden in ("PRIVATE_BODY", "workspace instructions", "shadow", "nested"))
    assert any("duplicate skill" in line for line in skills.diagnostics)
    assert all(any(folder in line for line in skills.diagnostics) for folder in (
        "missing-description", "broken-yaml", "unsafe-constructor", "large-header",
    ))
    with pytest.raises(KeyError, match="Unknown skill"):
        skills.load("../review")
    with pytest.raises(ValueError, match="Could not load skill"):
        skills.load("lazy")
    with pytest.raises(ValueError, match="size limit"):
        skills.load("large")
    large.unlink()
    with pytest.raises(ValueError, match="Could not load skill"):
        skills.load("large")
    skills.discover()
    assert skills.get("large") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX symbolic link support")
def test_discovery_and_load_reject_symlink_replacement(tmp_path):
    user = tmp_path / "user"
    outside = write_skill(tmp_path / "outside", "review", name="review", body="outside the roots")
    path = write_skill(user, "review", name="review")
    (user / "linked-directory").symlink_to(outside.parent, target_is_directory=True)
    (user / "linked-file").mkdir()
    (user / "linked-file" / "SKILL.md").symlink_to(outside)
    workspace = tmp_path / "linked-root"
    workspace.symlink_to(outside.parent.parent, target_is_directory=True)

    manager = SkillManager(user, workspace)
    manager.discover()
    assert [skill.path for skill in manager.list()] == [path]
    assert any("linked-file" in diagnostic for diagnostic in manager.diagnostics)
    assert any("linked-root" in diagnostic for diagnostic in manager.diagnostics)
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="Could not load skill"):
        manager.load("review")

    project = tmp_path / "project"
    project.mkdir()
    (project / ".agents").symlink_to(outside.parent.parent, target_is_directory=True)
    write_skill(outside.parent.parent / "skills", "hidden", name="external")
    manager = SkillManager(tmp_path / "empty", project / ".agents" / "skills")
    manager.discover()
    assert not manager.list()
    assert manager.diagnostics


def test_rpc_injects_only_discovered_skill_metadata(tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    path = write_skill(workspace / ".agents" / "skills", "lint", name="lint", body="PRIVATE_BODY")
    monkeypatch.setenv("MCODE_USER_SKILLS_DIR", str(tmp_path / "empty"))
    monkeypatch.setenv("MCODE_SYSTEM_PROMPT", "Existing system instructions")
    provider = Provider(response("done"))
    monkeypatch.setattr(rpc, "LLM", lambda config: provider)

    async def exercise():
        output = StringIO()
        kernel = rpc.RpcKernel(output, store=SessionStore(tmp_path / "sessions"))
        assert await kernel.handle(json.dumps({
            "id": 1, "method": "initialize", "params": {"workspace": str(workspace), "model": "test"},
        }))
        assert await kernel.handle(json.dumps({"id": 2, "method": "prompt", "params": {"text": "Review"}}))
        await kernel._prompt_task
        assert kernel._skills.load("lint") == "PRIVATE_BODY"
        messages = provider.requests[0]
        assert messages[0].role == "system"
        assert "Existing system instructions" in messages[0].content
        assert str(path) in messages[0].content and "<name>lint</name>" in messages[0].content
        assert "PRIVATE_BODY" not in messages[0].content
        assert {tool.name for tool in kernel._harness.tools.list()} == {
            "read", "write", "edit", "ls", "search", "bash", "background_status", "background_kill",
        }
        await kernel._shutdown()

    asyncio.run(exercise())
