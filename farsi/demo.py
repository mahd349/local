# D:\Python\farsi\demo.py
"""یه دمو ساده که نشون میده همه تکه‌ها می‌تونن با هم کار کنن."""
from __future__ import annotations

import sys
from . import router, compose, intent, nlg, usage, corpus, frames, lexicon

def chat_loop():
    """یه حلقه‌ی ساده که نشون میده سیستم می‌تونه بفهمه و جواب بده."""
    print("سیستم آماده‌ست. تایپ کن 'exit' برای خروج.")
    print()
    
    # اتصال به پایگاه‌ها
    udb = usage.connect()
    cdb = corpus.connect()
    tdb = compose.connect()
    ldb = lexicon.connect()
    fdb = frames.connect()
    idb = intent.prepare()
    
    while True:
        try:
            user_input = input("شما: ").strip()
            if not user_input:
                continue
            if user_input.lower() in ('exit', 'quit', 'خروج'):
                print("خداحافظ!")
                break
            
            # مرحله ۱: تشخیص نوع درخواست
            route_kind, cues = router.classify(user_input)
            print(f"  [فهمیدم: {route_kind}]")
            
            # مرحله ۲: بر اساس نوع، تصمیم بگیر
            if route_kind == 'sense':
                # معنا می‌خواد
                print("  [معنای کلمه رو توضیح میدم...]")
                # اینجا می‌تونیم از sense استفاده کنیم
                
            elif route_kind == 'find_files':
                # فایل می‌خواد
                print("  [دنبال فایل می‌گردم...]")
                # اینجا می‌تونیم از orchestra استفاده کنیم
                
            elif route_kind == 'code':
                # کد می‌خواد
                print("  [هنوز نمی‌تونم کد بنویسم، ولی فهمیدم چی می‌خوای]")
                
            else:
                # گفتگوی عادی
                print("  [جواب میدم...]")
                # اینجا می‌تونیم از compose استفاده کنیم
                report = compose.compose(
                    tdb, cdb, udb, ldb, fdb, user_input, limit=2
                )
                
                if report['candidates']:
                    best = report['candidates'][0]
                    print(f"دستیار: {best['text']}")
                else:
                    print(f"دستیار: {report.get('reason', 'نتونستم جواب بدم')}")
            
            print()
            
        except KeyboardInterrupt:
            print("\nخداحافظ!")
            break
        except Exception as e:
            print(f"  [خطا: {e}]")
            print()
    
    # بستن اتصال‌ها
    udb.close()
    cdb.close()
    tdb.close()
    ldb.close()
    fdb.close()
    idb.close()

if __name__ == '__main__':
    chat_loop()