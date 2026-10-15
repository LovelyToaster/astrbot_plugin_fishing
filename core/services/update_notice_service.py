"""Validate internal releases and send unseen updates once per player."""

import asyncio
import json
import re
import weakref
from pathlib import Path


def parse_version(version):
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("内部版本必须使用三段数字，如 1.0.0")
    return tuple(int(part) for part in version.split("."))


class UpdateNoticeService:
    def __init__(self, repo, user_repo, releases_path):
        self.repo = repo
        self.user_repo = user_repo
        self._locks = weakref.WeakValueDictionary()
        self.releases = json.loads(Path(releases_path).read_text(encoding="utf-8-sig"))
        if not isinstance(self.releases, list) or not self.releases:
            raise ValueError("更新日志不能为空")
        previous = None
        for release in self.releases:
            version = parse_version(release["version"])
            if previous is not None and version <= previous:
                raise ValueError("更新日志版本必须严格递增")
            if not isinstance(release.get("date"), str) or not release["date"]:
                raise ValueError("更新日志缺少日期")
            changes = release.get("changes")
            if not isinstance(changes, list) or not changes or any(
                not isinstance(change, str) or not change.strip() for change in changes
            ):
                raise ValueError("更新日志需要非空的更新内容")
            previous = version
        self.current_version = self.releases[-1]["version"]
        self.repo.initialize_existing_users(self.current_version)

    def initialize_user(self, user_id):
        self.repo.initialize_user(str(user_id), self.current_version)

    @staticmethod
    def format_releases(releases):
        return "\n\n".join(
            "内部版本 {version}（{date}）\n".format(**release)
            + "\n".join("• " + change for change in release["changes"])
            for release in releases
        )

    @staticmethod
    def split_text(text, limit=1500):
        return [text[index:index + limit] for index in range(0, len(text), limit)]

    async def notify(self, user_id, send):
        """send(text) must complete successfully before persisting acknowledgement."""
        user_id = str(user_id)
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        async with lock:
            user = self.user_repo.get_by_id(user_id)
            if user is None or getattr(user, "is_ai", False):
                return False
            last_version = self.repo.get_version(user_id)
            if last_version is None:
                self.initialize_user(user_id)
                return False
            if parse_version(last_version) >= parse_version(self.current_version):
                return False
            unread = [release for release in self.releases
                      if parse_version(release["version"]) > parse_version(last_version)]
            text = "钓鱼插件已更新！\n" + self.format_releases(unread)
            for part in self.split_text(text):
                result = await send(part)
                if result is False:
                    raise RuntimeError("更新通知发送失败")
            self.repo.mark_notified(user_id, self.current_version)
            return True
