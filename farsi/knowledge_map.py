# D:\Python\farsi\knowledge_map.py
"""دانش‌نامهٔ پروژه‌ها: چه پروژه‌ای چه کاری می‌کند و چطور به بقیه وصل است."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Dict, List, Optional

from agent.config import get_logger

log = get_logger("farsi.knowledge_map")

PROJECTS_ROOT = Path(r"D:\Python")
KNOWN_PROJECTS = {
    "agent": {
        "purpose": "اتوماسیون مرورگر و اجرای مأموریت‌ها",
        "key_files": ["cli.py", "console.py", "runner.py", "browser.py"],
    },
    "brain": {
        "purpose": "تولید و ارتقای کد پایتون",
        "key_files": ["planner.py", "assembler.py", "capability.py"],
    },
    "farsi": {
        "purpose": "درک و تولید زبان فارسی",
        "key_files": ["compose.py", "intent.py", "nlg.py"],
    },
}


class ProjectInfo:
    """اطلاعات یک پروژه."""
    
    def __init__(self, name: str, path: Path):
        self.name = name
        self.path = path
        self.purpose = KNOWN_PROJECTS.get(name, {}).get("purpose", "نامشخص")
        self.key_files = []
        self.imports = set()
        self.imported_by = set()
        self.summary = ""
    
    def scan(self):
        """اسکن فایل‌های کلیدی و استخراج importها."""
        if not self.path.exists():
            log.warning(f"پروژه {self.name} پیدا نشد: {self.path}")
            return
        
        # پیدا کردن فایل‌های کلیدی
        key_files = KNOWN_PROJECTS.get(self.name, {}).get("key_files", [])
        for fname in key_files:
            fpath = self.path / fname
            if fpath.exists():
                self.key_files.append(fpath)
        
        # استخراج importها از همه فایل‌های .py
        for py_file in self.path.glob("*.py"):
            if py_file.name.startswith("_"):
                continue
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if "." in alias.name:
                                root = alias.name.split(".")[0]
                                if root in KNOWN_PROJECTS:
                                    self.imports.add(root)
                    elif isinstance(node, ast.ImportFrom):
                        if node.module and "." in node.module:
                            root = node.module.split(".")[0]
                            if root in KNOWN_PROJECTS:
                                self.imports.add(root)
            except Exception as e:
                log.debug(f"خطا در پارس {py_file}: {e}")
        
        # ساخت خلاصه
        self.summary = self._build_summary()
    
    def _build_summary(self) -> str:
        """ساخت خلاصهٔ خوانا."""
        lines = [f"پروژه: {self.name}"]
        lines.append(f"هدف: {self.purpose}")
        lines.append(f"مسیر: {self.path}")
        if self.key_files:
            lines.append(f"فایل‌های کلیدی: {', '.join(f.name for f in self.key_files)}")
        if self.imports:
            lines.append(f"وابسته به: {', '.join(sorted(self.imports))}")
        if self.imported_by:
            lines.append(f"استفاده می‌شود توسط: {', '.join(sorted(self.imported_by))}")
        return "\n".join(lines)
    
    def to_dict(self) -> dict:
        """تبدیل به دیکشنری برای ذخیره."""
        return {
            "name": self.name,
            "path": str(self.path),
            "purpose": self.purpose,
            "key_files": [str(f) for f in self.key_files],
            "imports": sorted(self.imports),
            "imported_by": sorted(self.imported_by),
            "summary": self.summary,
        }


class KnowledgeMap:
    """نقشهٔ دانش کل سیستم."""
    
    def __init__(self):
        self.projects: Dict[str, ProjectInfo] = {}
        self.graph: Dict[str, List[str]] = {}  # وابستگی‌ها
    
    def scan(self):
        """اسکن همه پروژه‌ها."""
        log.info("شروع اسکن پروژه‌ها...")
        
        # اسکن هر پروژه
        for name in KNOWN_PROJECTS:
            path = PROJECTS_ROOT / name
            project = ProjectInfo(name, path)
            project.scan()
            self.projects[name] = project
        
        # ساخت گراف وابستگی
        for name, project in self.projects.items():
            for imported in project.imports:
                if imported in self.projects:
                    self.projects[imported].imported_by.add(name)
        
        # ساخت گراف نهایی
        self.graph = {
            name: list(project.imports)
            for name, project in self.projects.items()
        }
        
        log.info(f"اسکن کامل شد: {len(self.projects)} پروژه")
    
    def get_project(self, name: str) -> Optional[ProjectInfo]:
        """دریافت اطلاعات یک پروژه."""
        return self.projects.get(name)
    
    def find_project_for_file(self, file_path: Path) -> Optional[str]:
        """پیدا کردن پروژه‌ای که فایل متعلق به آن است."""
        file_path = file_path.resolve()
        for name, project in self.projects.items():
            try:
                file_path.relative_to(project.path.resolve())
                return name
            except ValueError:
                continue
        return None
    
    def get_dependencies(self, project_name: str) -> List[str]:
        """دریافت وابستگی‌های یک پروژه."""
        project = self.projects.get(project_name)
        return list(project.imports) if project else []
    
    def get_dependents(self, project_name: str) -> List[str]:
        """دریافت پروژه‌هایی که به این پروژه وابسته‌اند."""
        project = self.projects.get(project_name)
        return list(project.imported_by) if project else []
    
    def to_dict(self) -> dict:
        """تبدیل به دیکشنری برای ذخیره."""
        return {
            "projects": {name: proj.to_dict() for name, proj in self.projects.items()},
            "graph": self.graph,
        }
    
    def save(self, path: Path):
        """ذخیره نقشه در فایل JSON."""
        data = self.to_dict()
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info(f"نقشه ذخیره شد: {path}")
    
    def load(self, path: Path):
        """بارگذاری نقشه از فایل JSON."""
        data = json.loads(path.read_text(encoding="utf-8"))
        for name, proj_data in data["projects"].items():
            project = ProjectInfo(name, Path(proj_data["path"]))
            project.purpose = proj_data["purpose"]
            project.key_files = [Path(f) for f in proj_data["key_files"]]
            project.imports = set(proj_data["imports"])
            project.imported_by = set(proj_data["imported_by"])
            project.summary = proj_data["summary"]
            self.projects[name] = project
        self.graph = data["graph"]
        log.info(f"نقشه بارگذاری شد: {path}")


def build_map(save_path: Optional[Path] = None) -> KnowledgeMap:
    """ساخت نقشهٔ دانش."""
    kmap = KnowledgeMap()
    kmap.scan()
    if save_path:
        kmap.save(save_path)
    return kmap


if __name__ == "__main__":
    kmap = build_map(PROJECTS_ROOT / "knowledge_map.json")
    print("\n=== خلاصه پروژه‌ها ===")
    for name, project in kmap.projects.items():
        print(f"\n{project.summary}")