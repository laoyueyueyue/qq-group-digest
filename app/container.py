from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.config import ConfigManager
from app.database import Database
from app.llm import LLMClient
from app.onebot import OneBotHub
from app.paths import AppPaths
from app.scheduler import DigestScheduler
from app.service import DigestService
from app.services.asr_service import ASRService
from app.services.avatar_service import AvatarService
from app.services.backup_service import BackupService
from app.services.cross_profile_service import CrossProfileService
from app.services.group_service import GroupService
from app.services.knowledge_service import KnowledgeService
from app.services.media_backfill_service import MediaBackfillService
from app.services.media_service import MediaService
from app.services.ocr_batch_service import OCRBatchService
from app.services.ocr_service import OCRService
from app.services.monitor_service import MonitorService
from app.services.profile_service import ProfileService
from app.services.qa_service import QAService
from app.services.search_service import SearchService
from app.services.synthesis_service import SynthesisService
from app.services.task_manager import TaskManager
from app.storage.ocr_batch_repo import OCRBatchRepository


class AppContainer:
    """依赖注入容器：集中装配所有后端组件，消除导入期全局单例副作用，支持测试完全隔离。"""

    def __init__(self, paths: Optional[AppPaths] = None):
        self.paths = paths or AppPaths.default()
        self.paths.ensure_dirs()

        self.config_manager = ConfigManager(path=self.paths.config_path)
        self.db = Database(
            db_path=self.paths.db_path, tz_name=self.config_manager.config.timezone,
            blocked_by_group=lambda: self.config_manager.config.blocked_by_group(),
            media_dir=self.paths.media_dir,
        )
        self.task_manager = TaskManager()
        self.media_service = MediaService(
            self.config_manager,
            self.db,
            self.paths.media_dir,
        )
        self.asr_service = ASRService(
            self.config_manager,
            self.db,
            self.paths.media_dir,
            self.paths.models_dir,
        )
        self.db.media.set_asr_status_provider(self.asr_service.get_status_for_media)
        self.ocr_service = OCRService(self.config_manager, self.db.media, self.paths.media_dir)
        self.ocr_batch = OCRBatchService(
            OCRBatchRepository(self.db, self.config_manager), self.ocr_service,
            self.config_manager, self.task_manager,
        )
        self.db.media.set_ocr_status_provider(self.ocr_service.get_status_for_media)
        self.media_service.set_image_ready_callback(self.ocr_service.enqueue_if_enabled)
        self.media_service.set_audio_ready_callback(self.asr_service.enqueue_if_enabled)
        self.media_service.set_asr_queue_provider(self.asr_service.get_queue_summary)
        self.llm_client = LLMClient(self.db, cache_dir=self.paths.cache_dir)
        self.digest_service = DigestService(
            self.config_manager,
            self.db,
            self.llm_client,
            task_manager=self.task_manager,
            archives_dir=self.paths.archives_dir,
        )
        self.onebot_hub = OneBotHub(
            self.config_manager,
            self.db,
            self.digest_service,
            task_manager=self.task_manager,
            media_service=self.media_service,
        )
        self.media_backfill_service = MediaBackfillService(
            self.config_manager,
            self.db,
            self.onebot_hub,
            self.media_service,
            self.task_manager,
        )
        self.profile_service = ProfileService(
            self.config_manager,
            self.db,
            self.llm_client,
            self.task_manager,
            self.paths,
        )
        self.cross_profiles = CrossProfileService(
            self.config_manager, self.db, self.llm_client, self.task_manager, self.paths,
        )
        self.digest_scheduler = DigestScheduler(
            self.config_manager,
            self.db,
            self.digest_service,
            cache_dir=self.paths.cache_dir,
            profile_service=self.profile_service,
        )
        self.backup_service = BackupService(
            self.config_manager,
            self.db,
            self.digest_scheduler,
            self.paths,
        )
        self.avatar_service = AvatarService(avatars_dir=self.paths.avatars_dir)
        self.group_service = GroupService(self.config_manager, self.db)
        self.search_service = SearchService(self.config_manager, self.db)
        self.knowledge_service = KnowledgeService(self.config_manager, self.db)
        self.synthesis_service = SynthesisService(
            self.config_manager,
            self.db,
            self.llm_client,
            self.search_service,
            self.task_manager,
            self.paths,
        )
        self.qa_service = QAService(
            self.config_manager, self.db, self.llm_client, self.search_service
        )
        self.monitor_service = MonitorService(
            self.config_manager,
            self.db,
            self.llm_client,
            self.onebot_hub,
            self.digest_scheduler,
            self.paths,
        )

    @classmethod
    def from_root(cls, root_dir: Path, static_dir: Optional[Path] = None) -> "AppContainer":
        return cls(paths=AppPaths.from_root(root_dir, static_dir=static_dir))
