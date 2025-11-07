#!/usr/bin/env python3
import os
import io
import json
import math
import asyncio
import aiohttp
import base64
import datetime
from PIL import Image
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import BufferedInputFile
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
if not TELEGRAM_TOKEN:
    raise RuntimeError("TELEGRAM_TOKEN не виставлений у середовищі (змінна TELEGRAM_TOKEN в .env або env vars)")

PPFUN_URL = os.getenv("PPFUN_URL", "https://pixmap.fun")
USER_AGENT = os.getenv("USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36")
CONFIG_FILE = os.getenv("CONFIG_FILE", "config.json")
APIME_FILE = os.getenv("APIME_FILE", "apime.json")
TEMPLATE_FILE = os.getenv("TEMPLATE_FILE", "shablon.png")
STATS_FILE = os.getenv("STATS_FILE", "stats.json")

try:
    MAX_CONCURRENT_CHUNKS = int(os.getenv("MAX_CONCURRENT_CHUNKS", "4"))
except ValueError:
    MAX_CONCURRENT_CHUNKS = 4

try:
    POST_CHUNK_DELAY = float(os.getenv("POST_CHUNK_DELAY", "0.05"))
except ValueError:
    POST_CHUNK_DELAY = 0.05

OVERLAY_COLOR = (0, 255, 0, 200)
PROGRESS_COLOR = (0, 191, 205, 200)
REGRESS_COLOR = (255, 0, 0, 200)

BACKGROUND_COLOR = (0, 0, 0, 255)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://pixmap.fun/",
    "Origin": "https://pixmap.fun",
    "Connection": "keep-alive",
}

try:
    ALLOWED_CHAT_ID = int(os.getenv("ALLOWED_CHAT_ID", "-1002037657920"))
except ValueError:
    ALLOWED_CHAT_ID = -1002037657920

try:
    ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "7321639389"))
except ValueError:
    ALLOWED_USER_ID = 7321639389

def log(msg: str):
    ts = datetime.datetime.utcnow().isoformat()
    print(f"[{ts}] {msg}", flush=True)

def load_config(path=CONFIG_FILE):
    if not os.path.exists(path):
        raise FileNotFoundError("Не знайдено config.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def save_config(cfg, path=CONFIG_FILE):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def load_apime(path=APIME_FILE):
    if not os.path.exists(path):
        raise FileNotFoundError(f"Не знайдено {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def get_template_size(path=TEMPLATE_FILE):
    if not os.path.exists(path):
        raise FileNotFoundError("Не знайдено shablon.png")
    img = Image.open(path)
    w, h = img.size
    img.close()
    return w, h

def load_stats(path=STATS_FILE):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_stats(stats, path=STATS_FILE):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(stats, f)
    except Exception:
        pass

save_stats({})
log("Старт скрипта — stats.json очищено")

BOT_START_TS = datetime.datetime.utcnow().timestamp()
log(f"BOT_START_TS = {BOT_START_TS}")

class Color:
    def __init__(self, index, rgb):
        self.index = index
        if len(rgb) == 3:
            self.rgb = (rgb[0], rgb[1], rgb[2], 255)
        else:
            self.rgb = tuple(rgb)

class EnumColorPixelplanet:
    ENUM = []

    @staticmethod
    def getColors(canvas):
        EnumColorPixelplanet.ENUM = []
        colors = canvas.get("colors", [])
        for i, c in enumerate(colors):
            EnumColorPixelplanet.ENUM.append(Color(i, c))

    @staticmethod
    def index(i):
        if not EnumColorPixelplanet.ENUM:
            return Color(0, (0, 0, 0, 255))
        for color in EnumColorPixelplanet.ENUM:
            if i == color.index:
                return color
        return EnumColorPixelplanet.ENUM[0]

class Matrix:
    def __init__(self):
        self.start_x = None
        self.start_y = None
        self.width = None
        self.height = None
        self.matrix = {}

    def add_coords(self, x, y, w, h):
        self.start_x = x
        self.start_y = y
        self.width = w
        self.height = h

    def set_pixel(self, x, y, color: Color):
        if x not in self.matrix:
            self.matrix[x] = {}
        self.matrix[x][y] = color

    def get_pixel_rgba(self, x, y):
        try:
            return self.matrix[x][y].rgb
        except Exception:
            return (0, 0, 0, 0)

def crop_template_and_update_config(config_path=CONFIG_FILE, template_path=TEMPLATE_FILE):
    if not os.path.exists(template_path):
        log("crop: shablon.png не знайдено")
        return (0, 0, None, None)
    img = Image.open(template_path).convert("RGBA")
    alpha = img.split()[3]
    bbox = alpha.getbbox()
    if bbox is None:
        img.close()
        log("crop: шаблон повністю прозорий або пустий, нічого не обрізаю")
        return (0, 0, img.width, img.height)
    left, top, right, bottom = bbox
    new_w = right - left
    new_h = bottom - top
    if left == 0 and top == 0 and right == img.width and bottom == img.height:
        img.close()
        log("crop: немає прозорих країв — обрізання не потрібне")
        return (0, 0, img.width, img.height)
    cropped = img.crop(bbox)
    cropped.save(template_path)
    img.close()
    log(f"crop: обрізано shablon.png — left={left}, top={top}, new_w={new_w}, new_h={new_h}")
    try:
        cfg = load_config(config_path)
    except Exception:
        cfg = {}
    old_x = int(cfg.get("start_x", 0))
    old_y = int(cfg.get("start_y", 0))
    new_x = old_x + left
    new_y = old_y + top
    cfg["start_x"] = new_x
    cfg["start_y"] = new_y
    save_config(cfg, config_path)
    log(f"crop: оновлено config.json start_x {old_x} -> {new_x}, start_y {old_y} -> {new_y}")
    return (left, top, new_w, new_h)

async def fetch_chunk(session, canvas_id, canvasoffset, ix, iy, target: Matrix):
    url = f"{PPFUN_URL}/chunks/{canvas_id}/{ix}/{iy}.bmp"
    attempts = 0
    while True:
        try:
            async with session.get(url, timeout=30) as resp:
                data = await resp.read()
                offset = int(-canvasoffset * canvasoffset / 2)
                off_x = ix * 256 + offset
                off_y = iy * 256 + offset
                target_set = target.set_pixel
                enum_index = EnumColorPixelplanet.index

                if resp.status != 200:
                    if len(data) == 0:
                        clr = enum_index(0)
                        for i in range(256 * 256):
                            tx = off_x + (i % 256)
                            ty = off_y + (i // 256)
                            target_set(tx, ty, clr)
                    else:
                        i = 0
                        mv = memoryview(data)
                        for b in mv:
                            tx = off_x + (i % 256)
                            ty = off_y + (i // 256)
                            bcl = b & 0x7F
                            target_set(tx, ty, enum_index(bcl))
                            i += 1
                else:
                    if len(data) == 0:
                        clr = enum_index(0)
                        for i in range(256 * 256):
                            tx = off_x + (i % 256)
                            ty = off_y + (i // 256)
                            target_set(tx, ty, clr)
                    else:
                        i = 0
                        mv = memoryview(data)
                        for b in mv:
                            tx = off_x + (i % 256)
                            ty = off_y + (i // 256)
                            bcl = b & 0x7F
                            target_set(tx, ty, enum_index(bcl))
                            i += 1

                if POST_CHUNK_DELAY:
                    await asyncio.sleep(POST_CHUNK_DELAY)

                break
        except Exception as e:
            attempts += 1
            log(f"fetch_chunk error {e} attempt {attempts} ix={ix} iy={iy}")
            if attempts > 3:
                raise
            await asyncio.sleep(1)
            continue

async def get_area(canvas_id, canvas, x, y, w, h):
    matrix = Matrix()
    matrix.add_coords(x, y, w, h)
    canvasoffset = math.pow(canvas["size"], 0.5)
    offset = int(-canvasoffset * canvasoffset / 2)
    xc = (x - offset) // 256
    wc = (x + w - offset) // 256
    yc = (y - offset) // 256
    hc = (y + h - offset) // 256
    log(f"get_area: chunk range xc..wc = {xc}..{wc}, yc..hc = {yc}..{hc}")

    coords = []
    for iy in range(yc, hc + 1):
        for ix in range(xc, wc + 1):
            coords.append((ix, iy))

    total = len(coords)
    log(f"get_area: total chunks to fetch = {total}, batch size = {MAX_CONCURRENT_CHUNKS}")

    async with aiohttp.ClientSession(headers=DEFAULT_HEADERS) as session:
        for i in range(0, total, MAX_CONCURRENT_CHUNKS):
            batch = coords[i:i + MAX_CONCURRENT_CHUNKS]
            tasks = []
            for ix, iy in batch:
                tasks.append(asyncio.create_task(fetch_chunk(session, canvas_id, canvasoffset, ix, iy, matrix)))
            await asyncio.gather(*tasks)
            await asyncio.sleep(0.01)

    return matrix

def convert_template_to_palette(canvas):
    colors = canvas.get("colors", [])
    if not colors:
        log("convert_template_to_palette: палітра порожня")
        return
    palette = [tuple(c) for c in colors]
    if not os.path.exists(TEMPLATE_FILE):
        log("convert_template_to_palette: shablon.png не знайдено")
        return
    img = Image.open(TEMPLATE_FILE).convert("RGBA")
    px = img.load()
    w, h = img.size
    log(f"convert_template_to_palette: починаю для розміру {w}x{h}")
    for yy in range(h):
        for xx in range(w):
            r, g, b, a = px[xx, yy]
            if a == 0:
                continue
            best = None
            best_d = None
            for pr, pg, pb in palette:
                dr = r - pr
                dg = g - pg
                db = b - pb
                d = dr * dr + dg * dg + db * db
                if best_d is None or d < best_d:
                    best_d = d
                    best = (pr, pg, pb)
            if best is not None:
                px[xx, yy] = (best[0], best[1], best[2], a)
    img.save(TEMPLATE_FILE)
    img.close()
    log("convert_template_to_palette: завершено")

def blend_overlay_on_map(map_rgba, overlay_rgba):
    mr, mg, mb, ma = map_rgba
    or_, og, ob, oa = overlay_rgba
    if ma == 0:
        return map_rgba
    alpha = oa / 255.0
    inv = 1.0 - alpha
    rr = int(round(alpha * or_ + inv * mr))
    rg = int(round(alpha * og + inv * mg))
    rb = int(round(alpha * ob + inv * mb))
    return (rr, rg, rb, ma)

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

@dp.message(Command("check_progress"))
async def cmd_check_progress(message: types.Message):
    if not (message.chat.id == ALLOWED_CHAT_ID or message.from_user.id == ALLOWED_USER_ID):
        await message.reply("Немає доступу")
        log(f"check_progress: доступ заборонено user={getattr(message.from_user,'id',None)} chat={getattr(message.chat,'id',None)}")
        return

    log(f"Отримано /check_progress від user={message.from_user.id} name='{getattr(message.from_user,'first_name','')}' chat={message.chat.id}")

    try:
        cfg = load_config()
    except Exception as e:
        await message.reply("Не можу прочитати config.json: " + str(e))
        log(f"check_progress: помилка load_config {e}")
        return

    apime_file = cfg.get("apime_file", "apime.json")
    try:
        apime = load_apime(apime_file)
    except Exception as e:
        await message.reply("Не можу прочитати apime.json: " + str(e))
        log(f"check_progress: помилка load_apime {e}")
        return

    canvas_id = str(cfg.get("canvas_id", "0"))
    if canvas_id not in apime.get("canvases", {}):
        await message.reply("Невірний canvas_id в config.json або відсутній у apime.json")
        log("check_progress: невірний canvas_id")
        return

    try:
        log("Починаю обрізку шаблону (crop_template_and_update_config)...")
        left, top, new_w_cropped, new_h_cropped = crop_template_and_update_config(CONFIG_FILE, TEMPLATE_FILE)
        log(f"Обрізка завершена. Зсув: left={left}, top={top}")
        cfg = load_config()
    except Exception as e:
        log(f"Помилка при обрізанні шаблону: {e}")
        left = top = 0

    try:
        start_x = int(cfg.get("start_x"))
        start_y = int(cfg.get("start_y"))
    except Exception:
        await message.reply("Неправильні start_x або start_y в config.json")
        log("check_progress: неправильні координати в config.json")
        return

    try:
        w, h = get_template_size(TEMPLATE_FILE)
    except Exception as e:
        await message.reply("Не можу прочитати shablon.png: " + str(e))
        log(f"check_progress: cannot read template {e}")
        return

    await message.reply(f"Починаю перевірку, це може зайняти деякий час...")
    log(f"Починаю завантаження ділянки: canvas={canvas_id} x={start_x} y={start_y} w={w} h={h}")

    canvas = apime["canvases"][canvas_id]
    EnumColorPixelplanet.getColors(canvas)

    try:
        matrix = await get_area(canvas_id, canvas, start_x, start_y, w, h)
        log("Ділянка успішно завантажена.")
    except Exception as e:
        log(f"Помилка при завантаженні чанків: {e}")
        await message.reply("Помилка при завантаженні чанків: " + str(e))
        return

    sh = Image.open(TEMPLATE_FILE).convert("RGBA")
    px_sh = sh.load()

    area_key = f"{canvas_id}_{start_x}_{start_y}_{w}x{h}"
    stats = load_stats()
    prev_mask_b64 = None
    if canvas_id in stats and "masks" in stats[canvas_id] and area_key in stats[canvas_id]["masks"]:
        prev_mask_b64 = stats[canvas_id]["masks"][area_key]
    prev_mask = None
    if prev_mask_b64:
        try:
            prev_bytes = base64.b64decode(prev_mask_b64)
            if len(prev_bytes) == w * h:
                prev_mask = prev_bytes
                log("prev mask завантажено з stats")
        except Exception:
            prev_mask = None

    curr_mask = bytearray(w * h)
    result = Image.new("RGBA", (w, h), BACKGROUND_COLOR)
    px_res = result.load()

    total_template_pixels = 0
    mismatch_count = 0
    match_count = 0

    for yy in range(h):
        for xx in range(w):
            sr, sg, sb, sa = px_sh[xx, yy]
            idx = yy * w + xx
            if sa == 0:
                px_res[xx, yy] = BACKGROUND_COLOR
                curr_mask[idx] = 0
                continue
            total_template_pixels += 1
            gx = start_x + xx
            gy = start_y + yy
            map_rgba = matrix.get_pixel_rgba(gx, gy)
            mr, mg, mb, ma = map_rgba
            if ma == 0 or (mr, mg, mb) != (sr, sg, sb):
                curr_mask[idx] = 2
                mismatch_count += 1
                if ma == 0:
                    px_res[xx, yy] = BACKGROUND_COLOR
                else:
                    px_res[xx, yy] = map_rgba
            else:
                curr_mask[idx] = 1
                match_count += 1
                px_res[xx, yy] = blend_overlay_on_map(map_rgba, OVERLAY_COLOR)

    if prev_mask is not None:
        for yy in range(h):
            for xx in range(w):
                idx = yy * w + xx
                pv = prev_mask[idx]
                cur = curr_mask[idx]
                if cur == 0:
                    continue
                gx = start_x + xx
                gy = start_y + yy
                map_rgba = matrix.get_pixel_rgba(gx, gy)
                if pv == 2 and cur == 1:
                    px_res[xx, yy] = blend_overlay_on_map(map_rgba, PROGRESS_COLOR)
                elif pv == 1 and cur == 2:
                    if map_rgba[3] == 0:
                        px_res[xx, yy] = BACKGROUND_COLOR
                    else:
                        px_res[xx, yy] = blend_overlay_on_map(map_rgba, REGRESS_COLOR)

    try:
        b64 = base64.b64encode(bytes(curr_mask)).decode('ascii')
        stats.setdefault(canvas_id, {})
        stats[canvas_id].setdefault("masks", {})[area_key] = b64
        save_stats(stats)
        log("Поточна маска збережена у stats.json")
    except Exception as e:
        log(f"Не вдалося зберегти маску: {e}")

    sh.close()

    percent = 0.0
    if total_template_pixels > 0:
        percent = (match_count / total_template_pixels) * 100.0
    percent_str = f"{percent:.2f}"

    stats = load_stats()
    prev = None
    if canvas_id in stats:
        prev = stats[canvas_id].get("last_match")

    stats.setdefault(canvas_id, {})
    stats[canvas_id]["last_match"] = match_count
    save_stats(stats)
    log(f"Збережено last_match={match_count} для canvas {canvas_id}")

    if prev is None:
        mismatch_text = f"{mismatch_count}"
    else:
        delta = match_count - prev
        sign = "-" if delta > 0 else "+"
        mismatch_text = f"{mismatch_count} ({sign}{delta})"
    reply_text = f"На pixmap.fun Україна співпадає з шаблоном на {percent_str} %\nПікселів не за шаблоном: {mismatch_text}"

    legend_text = "Зеленим пікселі за шаблоном, іншими кольорами - ні. Використовуй цю мапу щоб знайти пікселі, які потрібно замалювати"

    out = io.BytesIO()
    result.save(out, "PNG")
    out.seek(0)
    filename = "result.png"
    img_file = BufferedInputFile(out.getvalue(), filename)
    log("Підготовлено result.png до відправки, відправляю у чат...")

    try:
        await message.answer(reply_text)
        await message.answer_document(img_file, caption=legend_text)
        log("Файл result.png відправлено.")
    except Exception as e:
        log(f"Помилка відправки файлу: {e}")
        await message.reply("Помилка відправки файлів: " + str(e))
        return

@dp.message(Command("get"))
async def cmd_get(message: types.Message):
    log(f"Отримано /get від user={getattr(message.from_user,'id',None)} chat={getattr(message.chat,'id',None)}")
    try:
        cfg = load_config()
    except Exception as e:
        await message.reply("Не можу прочитати config.json: " + str(e))
        log(f"get: помилка load_config {e}")
        return

    if not os.path.exists(TEMPLATE_FILE):
        await message.reply("Не знайдено shablon.png")
        return
    try:
        with open(TEMPLATE_FILE, "rb") as f:
            buf = f.read()
    except Exception as e:
        await message.reply("Не можу відкрити shablon.png: " + str(e))
        log(f"get: помилка читання шаблону {e}")
        return
    start_x = int(cfg.get("start_x", 0))
    start_y = int(cfg.get("start_y", 0))
    coord_text = f"{start_x}_{start_y}"
    file = BufferedInputFile(buf, "shablon_cropped.png")
    kb = types.InlineKeyboardMarkup(inline_keyboard=[[ 
        types.InlineKeyboardButton(text="Копіювати координати", callback_data=f"copy_coords_{coord_text}")
    ]])
    log(f"Відправляю обрізаний шаблон та координати {coord_text}")
    await message.answer_document(file, caption=coord_text, reply_markup=kb)
    log("shablon_cropped.png відправлено.")

@dp.callback_query(lambda c: c.data and c.data.startswith("copy_coords_"))
async def cb_copy_coords(callback: types.CallbackQuery):
    coord = callback.data[len("copy_coords_"):]
    try:
        await callback.answer(coord, show_alert=True)
    except Exception:
        pass

@dp.message(Command("convert_template"))
async def cmd_convert_template(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        await message.reply("Немає доступу")
        return
    try:
        cfg = load_config()
    except Exception as e:
        await message.reply("Не можу прочитати config.json: " + str(e))
        log(f"convert_template: помилка load_config {e}")
        return
    apime_file = cfg.get("apime_file", "apime.json")
    try:
        apime = load_apime(apime_file)
    except Exception as e:
        await message.reply("Не можу прочитати apime.json: " + str(e))
        log(f"convert_template: помилка load_apime {e}")
        return
    canvas_id = str(cfg.get("canvas_id", "0"))
    if canvas_id not in apime.get("canvases", {}):
        await message.reply("Невірний canvas_id в config.json або відсутній у apime.json")
        return
    canvas = apime["canvases"][canvas_id]
    EnumColorPixelplanet.getColors(canvas)
    await message.reply("Починаю конвертацію шаблону у палітру канвасу...")
    try:
        convert_template_to_palette(canvas)
        await message.reply("Конвертація завершена.")
    except Exception as e:
        await message.reply("Помилка конвертації: " + str(e))
        log(f"convert_template: error {e}")

async def main():
    log("Бот запускається. Починаю polling...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log("Стоп клавіатурою")
    pass
