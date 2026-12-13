"""Hardware-design plugin — skills, a KiCad verification tool, and release-gate hooks."""

from pathlib import Path

from . import tools


def register(ctx):
    skills_dir = Path(__file__).parent / "skills"
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            skill_md = child / "SKILL.md"
            if child.is_dir() and skill_md.exists():
                ctx.register_skill(child.name, skill_md)

    ctx.register_tool(
        name="kicad_verify",
        toolset="hardware-design",
        schema=tools.KICAD_VERIFY_SCHEMA,
        handler=tools.kicad_verify,
        check_fn=tools.have_kicad,
    )

    ctx.register_hook("pre_tool_call", tools.pre_tool_call)
    ctx.register_hook("post_tool_call", tools.post_tool_call)
