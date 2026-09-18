# src/import_state.py

import json
import os
import time
from pathlib import Path
from dataclasses import dataclass
from enum import StrEnum

class ImportStage(StrEnum):
    SETUP = "setup"
    DOWNLOAD = "download"
    MODIFY = "modify"
    IMPORT = "import"

class ImportState:
    def __init__(self, path: str | Path, loader: str):
        self.path = Path(path)
        self.loader = loader
        self.state = {
            "loader": loader,
            "stages": {},
            "last_completed_stage": None,
        }

        self._load()

    def _load(self) -> None:
        """Load existing state and mark unfinished stages as interrupted."""
        if not self.path.exists():
            return

        with self.path.open("r", encoding="utf-8") as f:
            self.state = json.load(f)

        # Validate that this state belongs to the expected loader.
        if self.state.get("loader") != self.loader:
            raise ValueError(
                f"Import state belongs to loader "
                f"'{self.state.get('loader')}', expected '{self.loader}'."
            )

        # A stage left in "running" state means the previous process
        # was interrupted before it could mark the stage as completed.
        stages = self.state.setdefault("stages", {})

        for stage in stages.values():
            if stage.get("status") == "running":
                stage["status"] = "interrupted"
                stage["interrupted_at"] = time.time()

        # Persist the interrupted status immediately so that the state
        # file accurately reflects what happened even if the current
        # process subsequently fails.
        self.save()

    def reset(self, *, remove_file: bool = False) -> None:
        """Clear both in-memory and persisted progress."""
        self.state = {"loader": self.loader, "stages": {}, "last_completed_stage": None}
        if remove_file:
            self.path.unlink(missing_ok=True)
            self.path.with_suffix(".tmp").unlink(missing_ok=True)
        else:
            self.save()

    def is_complete(self, stage: ImportStage) -> bool:
        """Return True if the given stage completed successfully."""
        return (
            self.state
            .get("stages", {})
            .get(str(stage), {})
            .get("status")
            == "completed"
        )

    def get_stage_status(self, stage: ImportStage) -> str | None:
        """Return the current status of a stage."""
        return (
            self.state
            .get("stages", {})
            .get(str(stage), {})
            .get("status")
        )

    def get_last_completed_stage(self) -> ImportStage | None:
        """Return the last successfully completed stage."""
        value = self.state.get("last_completed_stage")

        if value is None:
            return None

        return ImportStage(value)

    def start(self, stage: ImportStage) -> None:
        """Mark a stage as running."""
        self.state.setdefault("stages", {})[str(stage)] = {
            "status": "running",
            "started_at": time.time(),
        }
        self.save()

    def complete(self, stage: ImportStage) -> None:
        """Mark a stage as successfully completed."""
        self.state.setdefault("stages", {})[str(stage)] = {
            "status": "completed",
            "completed_at": time.time(),
        }
        self.state["last_completed_stage"] = str(stage)
        self.save()

    def fail(self, stage: ImportStage, error: Exception) -> None:
        """Mark a stage as failed and store error information."""
        self.state.setdefault("stages", {})[str(stage)] = {
            "status": "failed",
            "error": str(error),
            "exception": type(error).__name__,
            "failed_at": time.time(),
        }
        self.save()

    def set_metadata(self, stage: ImportStage, **metadata) -> None:
        """Store or update metadata associated with a stage."""
        stage_state = self.state.setdefault("stages", {}).setdefault(
            str(stage),
            {},
        )

        stage_state.setdefault("metadata", {}).update(metadata)
        self.save()

    def get_metadata(self, stage: ImportStage) -> dict:
        """Return metadata associated with a stage."""
        return (
            self.state
            .get("stages", {})
            .get(str(stage), {})
            .get("metadata", {})
        )

    def save(self) -> None:
        """Atomically persist the current state to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = self.path.with_suffix(".tmp")

        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2)

        os.replace(tmp_path, self.path)

class ImportMode(StrEnum):
    CLEAN = "clean"
    OVERWRITE = "overwrite"
    RESUME = "resume"


@dataclass(frozen=True)
class ImportOptions:
    clean: bool = False
    overwrite: bool = False
    resume: bool = True

    def __post_init__(self) -> None:
        if self.clean and self.overwrite:
            raise ValueError(
                "clean and overwrite cannot both be enabled"
            )

        # CLEAN and OVERWRITE override the default resume=True.
        if self.clean or self.overwrite:
            object.__setattr__(self, "resume", False)
        elif not self.resume:
            raise ValueError(
                "Enable resume, overwrite, or clean."
            )

    @property
    def mode(self) -> ImportMode:
        if self.clean:
            return ImportMode.CLEAN
        if self.overwrite:
            return ImportMode.OVERWRITE
        return ImportMode.RESUME
