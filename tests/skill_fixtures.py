"""Sample skills shared by the skill bank tests."""

import io
import zipfile


REVIEW = """---
name: code-review-checklist
description: Review a change before it is merged, reading the diff for defects and risky edits. Use when someone asks to review a pull request or a commit.
category: engineering
tags: [review, git, quality]
version: 1.2.0
status: published
---

## When to Use

Before merging a change someone else wrote, or your own after a long session.

## Procedure

1. Read the description, then the diff, file by file.
2. Run the tests the change touches.
3. Note each defect with the line and the reason.

## Pitfalls

Approving because the tests pass.

## Verification

Every comment names a file and a line.
""" + "Lorem ipsum dolor sit amet consectetur. " * 30

PRINT = """---
name: Figure print and slice
description: Prepare a figure for 3D printing and slice it with supports. Use when someone wants to print a model.
tags: [impresion-3d, figura, slicer]
apps: [vulcan]
---

## Procedure

1. Check the mesh is watertight.
2. Orient the figure and add supports.
3. Slice and read the layer preview before printing.
""" + "Supports orientation layers nozzle filament resin. " * 20

SCROLL = """---
name: scroll-story
description: Build a scroll-driven landing page with pinned sections and animated reveals. Use when a web page must tell a story as the reader scrolls.
triggers:
  - Building a landing page with scroll animation
  - Pinning sections while content changes
---

# Scroll story

Use GSAP ScrollTrigger timelines. Keep one pinned section per idea.
""" + "Timeline pin scrub easing viewport section. " * 20


def make_library(root):
    (root / "code-review-checklist").mkdir(parents=True)
    (root / "code-review-checklist" / "SKILL.md").write_text(REVIEW, encoding="utf-8")
    (root / "code-review-checklist" / "references").mkdir()
    (root / "code-review-checklist" / "references" / "severity.md").write_text("# Severity\n\nblocker, major, minor\n", encoding="utf-8")
    (root / "figure-print").mkdir()
    (root / "figure-print" / "SKILL.md").write_text(PRINT, encoding="utf-8")
    (root / "README.md").write_text("# not a skill\n", encoding="utf-8")
    return root


def repo_zip(files: dict, commit="0123456789abcdef0123456789abcdef01234567", top="repo-main"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, text in files.items():
            archive.writestr(f"{top}/{path}", text)
        archive.comment = commit.encode()
    return buffer.getvalue()
