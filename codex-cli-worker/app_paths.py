"""Where Home Assistant's configuration folder is inside the app's container.

config.yaml maps homeassistant_config at /homeassistant, the Supervisor's default and the path the Claude add-on
uses, so a path copied from one assistant works in the other. Every module reads the folder from CONFIG_ROOT;
tests/test_config_root.py fails on any other spelling of it in the worker's code.

run.sh also runs this file before the server starts: it gives the owner's skills a folder that is in the app's backup,
links it into Codex's home, and puts the app's first skill there once.
"""
import os
import shutil
from pathlib import Path

CONFIG_ROOT = Path("/homeassistant")

# Versions before 0.6 mapped the folder at /config. Nothing in the container is there now. The name is kept only to
# read text from those versions: a saved task_root option, the owner's own instructions and schedules (the one-time
# scan in server.py), and the page instructions' sentence that maps an old path for Codex. Home Assistant itself
# still calls its folder /config inside its own container, so /config/ in its YAML is correct and stays.
OLD_CONFIG_ROOT = "/config"


def from_old_config_path(value: str, root: Path) -> str:
    """Return a path saved by a version before 0.6 as the same path under root (CONFIG_ROOT); others as they are."""
    if value == OLD_CONFIG_ROOT or value.startswith(OLD_CONFIG_ROOT + "/"):
        return root.as_posix() + value[len(OLD_CONFIG_ROOT):]
    return value


def link_owner_skills(home: Path, folder: Path) -> None:
    """Make folder, and make Codex load the skills in it through the link home/skills/owner.

    A link to another place is replaced; a real folder or file with that name stays, and so does everything beside
    it. An error is one log line, because the worker must start without the skills too.
    """
    link = home / "skills" / "owner"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            if os.readlink(link) == str(folder):
                return
            link.unlink()
        elif os.path.lexists(link):
            print(f"{link} is not a link; left alone, so Codex does not load the skills in {folder}.", flush=True)
            return
        link.symlink_to(folder)
    except OSError as error:
        print(f"Could not link {link} to {folder}: {error}", flush=True)


def add_starter_skills(source: Path, folder: Path, marker: Path) -> None:
    """Copy each skill in source to folder, on the first start only; marker records that it was done.

    A skill the owner changed or deleted later is never written again, and a folder with the same name stays as it
    is. Without folder there is nothing to do: link_owner_skills has logged why, and the next start tries again.
    """
    try:
        if marker.exists() or not folder.is_dir():
            return
        copies = []
        for skill in sorted(path for path in source.iterdir() if path.is_dir()):
            target = folder / skill.name
            if os.path.lexists(target):
                continue
            # Copy under another name first: a copy that stops halfway must not pass for the owner's folder.
            partial = folder / f".{skill.name}.partial"
            shutil.rmtree(partial, ignore_errors=True)
            shutil.copytree(skill, partial)
            copies.append((partial, target))
        # The marker comes before the skills appear: if it cannot be written, a deleted skill would come back.
        marker.touch()
        for partial, target in copies:
            partial.rename(target)
    except OSError as error:
        print(f"Could not add the app's first skills to {folder}: {error}", flush=True)


if __name__ == "__main__":
    OWNER_SKILLS = Path("/addon_config/skills")
    link_owner_skills(Path("/data/codex-home"), OWNER_SKILLS)
    add_starter_skills(Path("/usr/share/ha_codex/starter_skills"), OWNER_SKILLS, Path("/data/starter_skills_added"))
