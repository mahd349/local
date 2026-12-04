# D:\Python\farsi\knowledge_maptest.py
"""تست آفلاین نقشهٔ دانش."""
from __future__ import annotations

import sys
from pathlib import Path

from farsi.knowledge_map import KnowledgeMap, build_map


def test_scan():
    """تست اسکن پروژه‌ها."""
    print("تست ۱: اسکن پروژه‌ها")
    kmap = KnowledgeMap()
    kmap.scan()
    
    assert len(kmap.projects) > 0, "هیچ پروژه‌ای پیدا نشد"
    print(f"✓ {len(kmap.projects)} پروژه اسکن شد")
    
    # بررسی اینکه هر پروژه خلاصه دارد
    for name, project in kmap.projects.items():
        assert project.summary, f"پروژه {name} خلاصه ندارد"
    print("✓ همه پروژه‌ها خلاصه دارند")


def test_dependencies():
    """تست وابستگی‌ها."""
    print("\nتست ۲: وابستگی‌ها")
    kmap = build_map()
    
    # بررسی اینکه گراف ساخته شده
    assert len(kmap.graph) > 0, "گراف وابستگی خالی است"
    print(f"✓ گراف وابستگی ساخته شد: {len(kmap.graph)} گره")
    
    # بررسی یک پروژه خاص
    if "farsi" in kmap.projects:
        farsi = kmap.get_project("farsi")
        print(f"✓ پروژه farsi: {len(farsi.imports)} وابستگی، {len(farsi.imported_by)} وابسته")


def test_find_project():
    """تست پیدا کردن پروژه برای فایل."""
    print("\nتست ۳: پیدا کردن پروژه")
    kmap = build_map()
    
    # تست با یک فایل معروف
    test_file = Path(r"D:\Python\farsi\compose.py")
    if test_file.exists():
        project = kmap.find_project_for_file(test_file)
        assert project == "farsi", f"فایل باید متعلق به farsi باشد، نه {project}"
        print(f"✓ فایل {test_file.name} به درستی به پروژه {project} تعلق دارد")


def test_save_load():
    """تست ذخیره و بارگذاری."""
    print("\nتست ۴: ذخیره و بارگذاری")
    test_path = Path(r"D:\Python\test_knowledge_map.json")
    
    # ساخت و ذخیره
    kmap1 = build_map(test_path)
    assert test_path.exists(), "فایل ذخیره نشد"
    print(f"✓ نقشه ذخیره شد: {test_path}")
    
    # بارگذاری
    kmap2 = KnowledgeMap()
    kmap2.load(test_path)
    assert len(kmap2.projects) == len(kmap1.projects), "تعداد پروژه‌ها مطابقت ندارد"
    print(f"✓ نقشه بارگذاری شد: {len(kmap2.projects)} پروژه")
    
    # پاک کردن فایل تست
    test_path.unlink()


def main():
    """اجرای همه تست‌ها."""
    print("=== تست نقشهٔ دانش ===\n")
    
    try:
        test_scan()
        test_dependencies()
        test_find_project()
        test_save_load()
        
        print("\n=== همه تست‌ها موفق بودند ===")
        return 0
    except AssertionError as e:
        print(f"\n✗ خطا: {e}")
        return 1
    except Exception as e:
        print(f"\n✗ خطای غیرمنتظره: {e}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())