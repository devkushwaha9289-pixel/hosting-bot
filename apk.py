import asyncio
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "9270360710:AAEWlpojiDXbA25ixVNWQhAsSMbHr6T9zlA")  # @BotFather se milega
BUILD_TIMEOUT = 15 * 60  # 15 minute
MAX_ZIP_MB = 20          # Bot API download limit ~20MB


def safe_extract(zip_path: Path, dest: Path):
    """Zip-slip se bachne ke liye safe extract."""
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            target = (dest / member).resolve()
            if not str(target).startswith(str(dest.resolve())):
                raise ValueError("Unsafe zip file")
        z.extractall(dest)


def find_project_root(base: Path):
    for p in [base, *base.rglob("*")]:
        if p.is_dir() and (p / "gradlew").exists():
            return p
    return None


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Namaste! Apna Android Studio project ZIP bhejo "
        "(build/.gradle folder hata ke). Main APK bana ke de dunga."
    )


async def handle_zip(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc.file_name.lower().endswith(".zip"):
        await update.message.reply_text("Sirf .zip file bhejo.")
        return
    if doc.file_size > MAX_ZIP_MB * 1024 * 1024:
        await update.message.reply_text(f"ZIP {MAX_ZIP_MB}MB se chhota hona chahiye.")
        return

    msg = await update.message.reply_text("ZIP download ho raha hai...")
    work = Path(tempfile.mkdtemp(prefix="apkbuild_"))
    try:
        zip_path = work / "project.zip"
        tg_file = await ctx.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(zip_path)

        src = work / "src"
        src.mkdir()
        safe_extract(zip_path, src)

        root = find_project_root(src)
        if not root:
            await msg.edit_text("gradlew file nahi mili. Poora project ZIP karo.")
            return

        gradlew = root / "gradlew"
        gradlew.chmod(0o755)
        await msg.edit_text("Build chal raha hai, 2-10 min lag sakte hain...")

        proc = await asyncio.create_subprocess_exec(
            str(gradlew), "assembleDebug", "--no-daemon", "--console=plain",
            cwd=root,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), BUILD_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await msg.edit_text("Build timeout ho gaya.")
            return

        log = out.decode(errors="ignore")
        apks = list(root.rglob("outputs/apk/debug/*.apk"))

        if proc.returncode != 0 or not apks:
            log_file = work / "build_log.txt"
            log_file.write_text(log[-20000:])
            await msg.edit_text("Build fail hua. Log bhej raha hu.")
            await update.message.reply_document(open(log_file, "rb"))
            return

        await msg.edit_text("Build ho gaya! APK bhej raha hu...")
        await update.message.reply_document(
            open(apks[0], "rb"), filename=apks[0].name
        )
    except Exception as e:
        await msg.edit_text(f"Error: {e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_zip))
    app.run_polling()


if __name__ == "__main__":
    main()
