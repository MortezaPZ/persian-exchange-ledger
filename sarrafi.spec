# -*- mode: python ; coding: utf-8 -*-
"""تنظیمات ساخت فایل اجرایی ویندوز.

ساخت با دستور:
    pyinstaller sarrafi.spec --noconfirm

خروجی در پوشه dist/ ساخته می‌شود و کاربر نهایی فقط روی فایل اجرایی
دابل‌کلیک می‌کند — نیازی به نصب پایتون ندارد.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# اپ‌های خود پروژه: همه زیرماژول‌ها لازم‌اند چون جنگو ماژول migrations و
# management/commands را به صورت پویا پیدا می‌کند و PyInstaller خودش
# متوجه این وابستگی‌ها نمی‌شود.
project_apps = ["accounts", "core", "ledger", "reports", "bots", "maintenance", "config"]

hidden = []
for app in project_apps:
    hidden += collect_submodules(app)

hidden += collect_submodules("django.contrib")
hidden += collect_submodules("django.db.backends.sqlite3")
hidden += collect_submodules("django.db.migrations")
hidden += [
    "django.core.management.commands.migrate",
    # collectstatic در اپ staticfiles است، نه در هسته مدیریت
    "django.contrib.staticfiles.management.commands.collectstatic",
    "django.template.loaders.filesystem",
    "django.template.loaders.app_directories",
    "whitenoise",
    "whitenoise.middleware",
    "whitenoise.storage",
    "waitress",
    "jdatetime",
    "openpyxl",
    "reportlab",
    "reportlab.pdfbase._fontdata",
    "dotenv",
    # روی ویندوز، پایتون پایگاه منطقه‌های زمانی ندارد و جنگو برای
    # Asia/Tehran به بسته tzdata نیاز دارد.
    "tzdata",
]

datas = [
    ("templates", "templates"),
    ("static", "static"),
]

# فایل‌های داده منطقه زمانی باید همراه برنامه بسته‌بندی شوند، وگرنه برنامه
# در اولین درخواست با خطای «منطقه زمانی پیدا نشد» می‌افتد.
datas += collect_data_files("tzdata")

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    # psycopg2 فقط برای حالت سرور با PostgreSQL لازم است؛ نسخه دسکتاپ
    # از SQLite استفاده می‌کند و نیازی به آن ندارد.
    excludes=["psycopg2", "tkinter", "matplotlib", "numpy", "pandas", "PyQt5"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="حسابداری صرافی",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="حسابداری صرافی",
)
