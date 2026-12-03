from pathlib import Path
from threading import RLock

from .schemas import AppSettings

DATA_DIR = Path(__file__).resolve().parents[1] / 'data'


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = RLock()

    def load(self) -> AppSettings:
        with self.lock:
            if not self.path.exists():
                return AppSettings()
            return AppSettings.model_validate_json(self.path.read_text(encoding='utf-8'))

    def save(self, settings: AppSettings) -> AppSettings:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # 原子替换避免进程在写入中断时留下半份 JSON。
            temp = self.path.with_suffix('.tmp')
            temp.write_text(settings.model_dump_json(indent=2), encoding='utf-8')
            temp.replace(self.path)
            return settings
