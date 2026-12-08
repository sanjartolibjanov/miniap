"""
zaxira.py — aiogram 3 + SQLite botlar uchun ZAXIRA va TIKLASH moduli.

  • Yopiq Telegram kanalga avtomatik zaxira (har N soatda) + /zaxira buyrug'i
  • /tiklash — kanaldagi zaxira fayllarini botga forward qilib, bazani qaytarish
  • Botni qayta ishga tushirmasdan tiklaydi (Render/Railway/Docker — hammasida ishlaydi)

Ulash (qisqacha, to'liq qo'llanma README.md da):

    from zaxira import Zaxira
    z = Zaxira(bot, db_path='/data/bot.db', admin_ids={123456789}, name='mybot')
    z.apply_pending()            # bazani ochishdan OLDIN (init_db dan oldin)
    dp.include_router(z.router)  # boshqa routerlardan OLDIN
    asyncio.create_task(z.loop())
"""
import asyncio, inspect, io, json, logging, os, re, shutil, sqlite3, tarfile, tempfile, time
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

log = logging.getLogger('zaxira')
HOURS_LIST = [1, 3, 6, 12, 24]
PART_LIMIT = 19 * 1024 * 1024  # bot 20 MB dan katta faylni yuklab ololmaydi


class ZaxiraError(Exception):
    pass


class Zaxira:
    def __init__(self, bot: Bot, db_path: str, admin_ids, name: str = 'bot',
                 extra_dirs: dict | None = None, users_table: str = 'users',
                 tz_offset: int = 5 * 3600, default_hours: int = 6, on_restored=None):
        """
        bot          — aiogram Bot
        db_path      — SQLite baza fayli (masalan /data/bot.db)
        admin_ids    — adminlar ID lari (set/list)
        name         — bot nomi; boshqa botning zaxirasi adashib tiklanmasligi uchun arxivga yoziladi
        extra_dirs   — bazadan tashqari zaxiralanadigan papkalar: {'ads': '/data/ads'}
        users_table  — foydalanuvchilar jadvali (sonini ko'rsatish uchun); yo'q bo'lsa — ko'rsatilmaydi
        tz_offset    — vaqt mintaqasi soniyada (O'zbekiston = 5*3600)
        on_restored  — tiklangandan keyin chaqiriladi (masalan init_db — yangi ustunlarni qo'shish uchun)
        """
        self.bot, self.db, self.name = bot, db_path, name
        self.admins = {int(x) for x in admin_ids}
        self.extra = dict(extra_dirs or {})
        self.users_table, self.tz, self.default_hours = users_table, tz_offset, default_hours
        self.on_restored = on_restored
        self.pending = db_path + '.tiklash'           # tayyor zaxira (qayta ishga tushganda ham qo'llanadi)
        self.running = False
        self.sessions: dict[int, dict] = {}           # admin_id -> tiklash sessiyasi
        self.router = Router(name='zaxira')
        self._register()

    # ------------------------------------------------------------------ sozlamalar (bazaning o'zida saqlanadi)
    def _c(self):
        c = sqlite3.connect(self.db, timeout=20)
        c.execute('CREATE TABLE IF NOT EXISTS zaxira_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        return c

    def get(self, key, default=''):
        try:
            with self._c() as c:
                r = c.execute('SELECT value FROM zaxira_settings WHERE key=?', (key,)).fetchone()
            return r[0] if r else default
        except sqlite3.Error:
            return default

    def set(self, key, value):
        with self._c() as c:
            c.execute('INSERT OR REPLACE INTO zaxira_settings(key,value) VALUES(?,?)', (key, str(value)))

    def hours(self):
        try:
            h = int(self.get('hours', str(self.default_hours)))
        except ValueError:
            h = self.default_hours
        return h if h in HOURS_LIST else self.default_hours

    def last(self):
        try:
            v = json.loads(self.get('last', '') or 'null')
        except ValueError:
            v = None
        return v if isinstance(v, dict) else None

    # ------------------------------------------------------------------ yordamchilar
    def _stamp(self, ts): return time.strftime('%Y-%m-%d_%H-%M', time.gmtime(ts + self.tz))
    def _when(self, ts): return time.strftime('%d.%m.%Y %H:%M', time.gmtime(int(ts or 0) + self.tz))
    @staticmethod
    def _num(n): return f'{int(n):,}'.replace(',', ' ')
    def is_admin(self, uid): return uid in self.admins

    def _count_users(self, path):
        c = sqlite3.connect(path)
        try:
            return c.execute(f'SELECT COUNT(*) FROM "{self.users_table}"').fetchone()[0]
        except sqlite3.Error:
            return None
        finally:
            c.close()

    async def _notify(self, text, kb=None):
        for a in self.admins:
            try:
                await self.bot.send_message(a, text, parse_mode='HTML', reply_markup=kb)
            except Exception:
                pass

    # ------------------------------------------------------------------ ZAXIRA OLISH
    def _build(self, work, ts):
        """Bazaning izchil nusxasi (SQLite backup API) + papkalar → .tar.gz → 19 MB li qismlar."""
        snap = os.path.join(work, 'bot.db')
        src = sqlite3.connect(self.db, timeout=60); dst = sqlite3.connect(snap)
        try:
            src.backup(dst)                 # bot ishlab turganda ham buzilmagan nusxa
        finally:
            dst.close(); src.close()
        users = self._count_users(snap)
        man = json.dumps({'bot': self.name, 'version': 1, 'created_at': ts, 'users': users,
                          'dirs': list(self.extra)}, ensure_ascii=False, indent=2).encode()
        arch = os.path.join(work, f'{self.name}-zaxira-{self._stamp(ts)}.tar.gz')
        with tarfile.open(arch, 'w:gz', compresslevel=6) as t:
            ti = tarfile.TarInfo('manifest.json'); ti.size = len(man); ti.mtime = ts
            t.addfile(ti, io.BytesIO(man))
            t.add(snap, arcname='bot.db')
            for key, d in self.extra.items():
                if os.path.isdir(d):
                    for f in sorted(os.listdir(d)):
                        if os.path.isfile(os.path.join(d, f)):
                            t.add(os.path.join(d, f), arcname=f'{key}/{f}')
        os.remove(snap)
        size = os.path.getsize(arch)
        if size <= PART_LIMIT:
            return [arch], size, users
        parts = []
        with open(arch, 'rb') as f:
            i = 0
            while chunk := f.read(PART_LIMIT):
                i += 1; p = f'{arch}.{i:03d}'
                with open(p, 'wb') as o: o.write(chunk)
                parts.append(p)
        os.remove(arch)
        return parts, size, users

    async def _send(self, chat_id, path, caption):
        data = await asyncio.to_thread(lambda: open(path, 'rb').read())
        for _ in range(4):
            try:
                return await self.bot.send_document(chat_id, BufferedInputFile(data, filename=os.path.basename(path)),
                                                    caption=caption, parse_mode='HTML', request_timeout=300)
            except TelegramRetryAfter as e:
                await asyncio.sleep(int(e.retry_after) + 1)
        raise ZaxiraError('Telegram juda tez deb rad etdi, keyinroq urinib ko‘ring')

    async def run(self, reason='auto'):
        """Zaxira olib kanalga yuboradi. Natija (dict) qaytaradi yoki ZaxiraError."""
        chat = self.get('chat_id')
        if self.running: raise ZaxiraError('Zaxira olinmoqda, biroz kuting')
        if not chat: raise ZaxiraError('Zaxira kanali ulanmagan')
        self.running = True; ts = int(time.time()); t0 = time.monotonic()
        work = tempfile.mkdtemp(prefix='zaxira-')
        try:
            parts, size, users = await asyncio.to_thread(self._build, work, ts)
            n = len(parts)
            for i, p in enumerate(parts):
                cap = ''
                if i == 0:
                    cap = (f'💾 <b>Zaxira: {escape(self.name)}</b>\n🕒 {self._when(ts)}\n'
                           + (f'👥 {self._num(users)} foydalanuvchi · ' if users is not None else '')
                           + f'{size / 1048576:.1f} MB\n')
                cap += f'📦 Qism {i + 1}/{n}' if n > 1 else '📦 Bitta fayl'
                if i == 0: cap += '\n\nTiklash: botga /tiklash yozing va shu zaxiraning barcha qismlarini forward qiling.'
                await self._send(chat, p, cap)
            res = {'at': ts, 'ok': True, 'users': users, 'size': size, 'parts': n, 'reason': reason,
                   'sec': round(time.monotonic() - t0)}
            self.set('last', json.dumps(res))
            log.info('Zaxira yuborildi: %s qism, %.1f MB', n, size / 1048576)
            return res
        except Exception as e:
            msg = str(e) or type(e).__name__
            self.set('last', json.dumps({'at': ts, 'ok': False, 'error': msg, 'reason': reason}))
            log.warning('Zaxira olinmadi: %s', msg)
            await self._notify(f'⚠️ <b>Zaxira olinmadi</b>\n{escape(msg)}\n\nBot zaxira kanalida admin ekanini tekshiring.')
            raise ZaxiraError(msg)
        finally:
            self.running = False
            shutil.rmtree(work, ignore_errors=True)

    async def loop(self):
        """Fon vazifasi: har N soatda avtomatik zaxira. asyncio.create_task(z.loop()) bilan ishga tushiring."""
        await asyncio.sleep(60)
        while True:
            try:
                if self.get('chat_id') and self.get('on', '1') == '1' and not self.running:
                    last = self.last() or {}
                    wait = 30 * 60 if last.get('ok') is False else self.hours() * 3600
                    if time.time() - int(last.get('at') or 0) >= wait:
                        try: await self.run('auto')
                        except ZaxiraError: pass
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Zaxira jadvali xatosi')
            await asyncio.sleep(60)

    async def link(self, chat_id):
        cid = str(chat_id).strip()
        if not re.fullmatch(r'-?\d+|@\w{4,}', cid): raise ZaxiraError('Kanal ID noto‘g‘ri (masalan: -1001234567890)')
        try:
            m = await self.bot.send_message(cid, f'✅ Bu kanal <b>{escape(self.name)}</b> botining zaxira kanali qilib ulandi.\n'
                                                 f'Har {self.hours()} soatda bu yerga bazaning to‘liq zaxirasi tushadi.', parse_mode='HTML')
        except Exception as e:
            raise ZaxiraError(f'Kanalga yozib bo‘lmadi: {e}. Botni kanalga admin qilib qo‘shing.')
        self.set('chat_id', m.chat.id); self.set('chat_title', m.chat.title or ''); self.set('on', '1')

        async def first():
            await asyncio.sleep(2)
            try: await self.run('ulandi')
            except ZaxiraError: pass
        asyncio.create_task(first())

    # ------------------------------------------------------------------ TIKLASH
    def apply_pending(self):
        """Tayyor zaxira bo'lsa — bazani almashtiradi. Bot ishga tushganda (bazani ochishdan oldin) ham chaqiring."""
        if not os.path.exists(self.pending): return False
        try:
            for suf in ('', '-wal', '-shm'):          # hozirgi baza …tiklashdan-oldin nomi bilan saqlanadi
                if os.path.exists(self.db + suf): shutil.copy2(self.db + suf, self.db + '.tiklashdan-oldin' + suf)
            for suf in ('-wal', '-shm'):
                if os.path.exists(self.db + suf): os.remove(self.db + suf)
            os.replace(self.pending, self.db)
            for key, d in self.extra.items():
                p = d.rstrip('/') + '.tiklash'
                if os.path.isdir(p):
                    shutil.rmtree(d, ignore_errors=True); os.replace(p, d)
            log.warning('Baza zaxiradan tiklandi')
            return True
        except Exception as e:
            log.error('Tiklashda xato: %s', e)
            return False

    @staticmethod
    def _part_info(name, caption):
        cap = re.search(r'Qism\s+(\d+)\s*/\s*(\d+)', caption or '', re.I)
        m = re.fullmatch(r'(.+\.tar\.gz)\.(\d{3})', name or '')
        if m: return m.group(1), int(m.group(2)), int(cap.group(2)) if cap else 0
        m = re.fullmatch(r'(.+\.tar\.gz)', name or '')
        if m: return m.group(1), 1, 1
        return None

    def _prepare(self, ses_dir, files):
        """Qismlarni birlashtiradi, ochadi, bazani tekshiradi → (papka, manifest)."""
        arch = os.path.join(ses_dir, 'zaxira.tar.gz')
        with open(arch, 'wb') as o:
            for i in sorted(files):
                with open(files[i], 'rb') as f: shutil.copyfileobj(f, o, 4 * 1024 * 1024)
        out = os.path.join(ses_dir, 'ochilgan'); shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
        with tarfile.open(arch, 'r:gz') as t:
            members = {m.name: m for m in t.getmembers() if m.isfile()}
            if 'manifest.json' not in members or 'bot.db' not in members: raise ValueError('Bu arxiv zaxira emas')
            man = json.loads(t.extractfile(members['manifest.json']).read().decode())
            if man.get('bot') != self.name:
                raise ValueError(f"Bu «{man.get('bot') or 'boshqa'}» botining zaxirasi, «{self.name}» niki emas")
            for name, m in members.items():
                if name == 'bot.db':
                    dest = os.path.join(out, 'bot.db')
                elif (mm := re.fullmatch(r'([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)', name)) and mm.group(1) in self.extra and '..' not in name:
                    os.makedirs(os.path.join(out, mm.group(1)), exist_ok=True); dest = os.path.join(out, name)
                else:
                    continue                          # xavfsizlik: boshqa hech narsa ochilmaydi
                with t.extractfile(m) as src, open(dest, 'wb') as dst: shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
        os.remove(arch)
        c = sqlite3.connect(os.path.join(out, 'bot.db'))
        try:
            if c.execute('PRAGMA quick_check').fetchone()[0] != 'ok': raise ValueError('Zaxiradagi baza buzilgan')
        finally:
            c.close()
        man['users'] = self._count_users(os.path.join(out, 'bot.db'))
        return out, man

    async def _try_prepare(self, message, ses, s):
        if ses.get('busy') or ses.get('ready'): return   # qismlar bir vaqtda kelsa — ikki marta ochilmasin
        ses['busy'] = True
        try:
            for i, n in enumerate(sorted(s['files']), 1):
                if n != i: return await message.answer(f'❌ {i}-qism yetishmayapti. Uni ham forward qiling.')
            try:
                out, man = await asyncio.to_thread(self._prepare, ses['dir'], s['files'])
            except Exception as e:
                return await message.answer(f'❌ Zaxirani ochib bo‘lmadi: {escape(str(e))}')
            ses['ready'] = out
            cur = self._count_users(self.db) if os.path.exists(self.db) else None
            txt = f"♻️ <b>Zaxira tayyor</b>\n\nBot: {escape(str(man.get('bot', '')))}\n🕒 {self._when(man.get('created_at', 0))}"
            if man.get('users') is not None: txt += f"\n👥 Zaxirada: {self._num(man['users'])} foydalanuvchi"
            if cur is not None: txt += f"\n📍 Hozirgi bazada: {self._num(cur)} foydalanuvchi"
            if cur is not None and man.get('users') is not None and man['users'] < cur:
                txt += '\n❗️ Zaxirada hozirgidan <b>kamroq</b> foydalanuvchi — to‘g‘ri zaxirani tanladingizmi?'
            txt += '\n\n⚠️ Hozirgi baza shu zaxira bilan <b>almashtiriladi</b> (hozirgisi …tiklashdan-oldin nomi bilan saqlanadi).'
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='✅ Tiklash', callback_data='zx:restore'),
                                                        InlineKeyboardButton(text='Bekor', callback_data='zx:cancel')]])
            await message.answer(txt, parse_mode='HTML', reply_markup=kb)
        finally:
            ses['busy'] = False

    def _new_session(self, uid):
        old = self.sessions.pop(uid, None)
        if old: shutil.rmtree(old['dir'], ignore_errors=True)
        self.sessions[uid] = {'dir': tempfile.mkdtemp(prefix='tiklash-'), 'sets': {}, 'ready': None}

    async def _receive(self, message: Message):
        ses = self.sessions[message.from_user.id]
        info = self._part_info(message.document.file_name, message.caption)
        if not info: return await message.answer('Bu zaxira fayli emas. Nomi …tar.gz yoki …tar.gz.001 bo‘lishi kerak.')
        if (message.document.file_size or 0) > 20 * 1024 * 1024:
            return await message.answer('Fayl 20 MB dan katta — Telegram bot uni yuklab ololmaydi.')
        base, idx, total = info
        s = ses['sets'].setdefault(base, {'total': 0, 'files': {}}); ses['last'] = base
        if total: s['total'] = total
        dest = os.path.join(ses['dir'], f'{base}.{idx:03d}')
        try:
            await self.bot.download(message.document, destination=dest)
        except Exception as e:
            return await message.answer(f'❌ Faylni yuklab bo‘lmadi: {escape(str(e))}')
        s['files'][idx] = dest; have = len(s['files'])
        if s['total'] and have >= s['total']: return await self._try_prepare(message, ses, s)
        kb = None if s['total'] else InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='✅ Hammasi yuborildi', callback_data='zx:ready')]])
        await message.answer(f"📥 {idx}-qism qabul qilindi ({have}{'/' + str(s['total']) if s['total'] else ''}).", reply_markup=kb)

    async def _do_restore(self, call: CallbackQuery, ses):
        out = ses['ready']
        try:
            shutil.copyfile(os.path.join(out, 'bot.db'), self.pending + '.tmp'); os.replace(self.pending + '.tmp', self.pending)
            for key, d in self.extra.items():
                p = d.rstrip('/') + '.tiklash'; shutil.rmtree(p, ignore_errors=True)
                src = os.path.join(out, key)
                if os.path.isdir(src): shutil.copytree(src, p)
                else: os.makedirs(p)
        except Exception as e:
            return await call.message.answer(f'❌ Tiklab bo‘lmadi: {escape(str(e))}')
        shutil.rmtree(ses['dir'], ignore_errors=True); self.sessions.pop(call.from_user.id, None)
        if self.apply_pending():                      # darhol, qayta ishga tushirmasdan
            if self.on_restored:
                try:
                    r = self.on_restored()
                    if inspect.isawaitable(r): await r
                except Exception as e:
                    log.error('on_restored xatosi: %s', e)
            users = self._count_users(self.db)
            txt = '✅ Baza zaxiradan tiklandi.' + (f'\n👥 {self._num(users)} foydalanuvchi' if users is not None else '')
            if self.get('chat_id'): txt += '\n💾 Zaxira kanali ham qayta ulandi.'
            return await call.message.answer(txt)
        # almashtirib bo'lmasa — qayta ishga tushganda apply_pending() qo'llaydi
        await call.message.answer('✅ Zaxira qabul qilindi. Bot qayta ishga tushib, bazani tiklaydi.')
        await asyncio.sleep(1.5)
        os._exit(1)

    # ------------------------------------------------------------------ handlerlar
    def _register(self):
        r = self.router
        admin = lambda m: bool(m.from_user and self.is_admin(m.from_user.id))
        in_restore = lambda m: admin(m) and m.from_user.id in self.sessions
        auto = lambda m: (admin(m) and m.from_user.id not in self.sessions and m.document is not None
                          and self._part_info(m.document.file_name, m.caption) is not None)

        @r.my_chat_member(F.chat.type == 'channel')
        async def on_channel(upd):
            chat = upd.chat
            st = getattr(upd.new_chat_member.status, 'value', upd.new_chat_member.status)
            cur = self.get('chat_id')
            if st == 'administrator':
                if cur and str(cur) == str(chat.id): return
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='💾 Zaxira kanali qilib ulash', callback_data=f'zx:link:{chat.id}')]])
                await self._notify(f'💾 <b>{escape(chat.title or "Kanal")}</b> — shu kanalni <b>zaxira kanali</b> qilib ulaymi?\n'
                                   f'Ulansa, darhol to‘liq zaxira, keyin har {self.hours()} soatda yangisi tushadi.\n\n'
                                   '⚠️ Kanal YOPIQ bo‘lsin: zaxirada foydalanuvchilar ma’lumotlari bor.', kb)
            elif cur and str(cur) == str(chat.id):
                await self._notify('⚠️ Bot zaxira kanalidan chiqarildi yoki adminlikdan olindi. Zaxira yuborilmaydi.')

        @r.message(Command('zaxira'), admin)
        async def cmd_backup(message: Message):
            await message.answer('💾 Zaxira olinmoqda…')
            try:
                res = await self.run('qo‘lda')
                u = f", {self._num(res['users'])} foydalanuvchi" if res.get('users') is not None else ''
                await message.answer(f"✅ Zaxira kanalga yuborildi ({res['parts']} qism{u}).")
            except ZaxiraError as e:
                await message.answer(f'❌ {e}')

        @r.message(Command('zaxirakanal'), admin)
        async def cmd_link(message: Message):
            arg = (message.text or '').split(maxsplit=1)
            if len(arg) < 2: return await message.answer('Foydalanish: /zaxirakanal -1001234567890')
            try:
                await self.link(arg[1]); await message.answer('✅ Zaxira kanali ulandi, birinchi zaxira yuborilmoqda.')
            except ZaxiraError as e:
                await message.answer(f'❌ {e}')

        @r.message(Command('zaxiraholat'), admin)
        async def cmd_status(message: Message):
            last = self.last() or {}
            chat = self.get('chat_id')
            t = (f"💾 Kanal: {escape(self.get('chat_title') or chat or 'ulanmagan')}\n"
                 f"⏱ Har {self.hours()} soatda · {'yoqilgan' if self.get('on', '1') == '1' else 'o‘chirilgan'}\n")
            if last: t += f"🕒 Oxirgi: {self._when(last.get('at'))} — {'✅' if last.get('ok') else '❌ ' + escape(str(last.get('error', '')))}"
            await message.answer(t, parse_mode='HTML')

        @r.message(Command('tiklash'), admin)
        async def cmd_restore(message: Message):
            self._new_session(message.from_user.id)
            await message.answer('♻️ <b>Zaxiradan tiklash</b>\n\nZaxira kanalidan kerakli zaxiraning <b>barcha qismlarini</b> shu yerga forward qiling '
                                 '(…tar.gz yoki …tar.gz.001, .002 …).\n\nBekor qilish: /bekor', parse_mode='HTML')

        @r.message(Command('bekor'), in_restore)
        async def cmd_cancel(message: Message):
            ses = self.sessions.pop(message.from_user.id, None)
            if ses: shutil.rmtree(ses['dir'], ignore_errors=True)
            await message.answer('Tiklash bekor qilindi.')

        @r.message(F.document, in_restore)
        async def on_file(message: Message):
            await self._receive(message)

        @r.message(F.document, auto)
        async def on_file_auto(message: Message):   # /tiklash yozmasdan forward qilinsa ham ishlaydi
            if message.from_user.id not in self.sessions:
                self._new_session(message.from_user.id)
                await message.answer('♻️ Zaxira fayli keldi — tiklash boshlandi. Qolgan qismlarini ham forward qiling. Bekor qilish: /bekor')
            await self._receive(message)

        @r.callback_query(F.data.startswith('zx:'))
        async def on_cb(call: CallbackQuery):
            if not call.from_user or not self.is_admin(call.from_user.id):
                return await call.answer('Ruxsat yo‘q', show_alert=True)
            data = call.data or ''
            if m := re.fullmatch(r'zx:link:(-?\d+)', data):
                try:
                    await self.link(m.group(1))
                    await call.answer('✅ Zaxira kanali ulandi. Birinchi zaxira hozir yuboriladi.', show_alert=True)
                    try: await call.message.edit_reply_markup(reply_markup=None)
                    except Exception: pass
                except ZaxiraError as e:
                    await call.answer(str(e)[:190], show_alert=True)
                return
            ses = self.sessions.get(call.from_user.id)
            if data == 'zx:ready':
                if not ses or not ses['sets']: return await call.answer('Fayl kelmadi. /tiklash yozing.', show_alert=True)
                await call.answer('Tekshirilmoqda…')
                return await self._try_prepare(call.message, ses, ses['sets'][ses.get('last') or list(ses['sets'])[-1]])
            if data == 'zx:cancel':
                if ses: shutil.rmtree(ses['dir'], ignore_errors=True)
                self.sessions.pop(call.from_user.id, None)
                return await call.answer('Bekor qilindi')
            if data == 'zx:restore':
                if not ses or not ses.get('ready'): return await call.answer('Zaxira tayyor emas. /tiklash dan boshlang.', show_alert=True)
                await call.answer('Tiklanmoqda…')
                await self._do_restore(call, ses)
