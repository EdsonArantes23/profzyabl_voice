import asyncio
import logging
import os
import re
import sqlite3
import tempfile
import json
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (Message, InlineQuery, InlineQueryResultCachedVoice, InlineQueryResultCachedDocument, ChosenInlineResult, ReplyKeyboardMarkup, KeyboardButton, BufferedInputFile)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation

TOKEN = os.environ['BOT_TOKEN']
ADMIN = int(os.environ['ADMIN_ID'])
PATH = Path(os.getenv('DATABASE_PATH', 'data/voices.db'))
PATH.parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(PATH)
db.row_factory = sqlite3.Row
db.execute('CREATE TABLE IF NOT EXISTS voices (id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT NOT NULL, unique_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL, uses INTEGER NOT NULL DEFAULT 0)')
with db:
    if 'author' not in {r['name'] for r in db.execute('PRAGMA table_info(voices)')}:
        db.execute("ALTER TABLE voices ADD COLUMN author TEXT NOT NULL DEFAULT ''")
dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
class Edit(StatesGroup):
    voice = State()
    title = State()
    author = State()
    edit_author = State()
    rename = State()
    delete = State()
    confirm = State()
    replace = State()
    restore = State()
    clear_all = State()
    bulk = State()
    bulk_author = State()
    bulk_new_author = State()

MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text='➕ Добавить'), KeyboardButton(text='✏️ Переименовать')],[KeyboardButton(text='🔄 Заменить'),KeyboardButton(text='🗑 Удалить')],[KeyboardButton(text='📋 Список'),KeyboardButton(text='🏆 Топ голосовых')],[KeyboardButton(text='💾 Резервная копия'),KeyboardButton(text='📥 Восстановить')],[KeyboardButton(text='👤 Изменить автора')],[KeyboardButton(text='🧹 Очистить базу')],[KeyboardButton(text='📄 Выгрузить список TXT'),KeyboardButton(text='🏆 Выгрузить топ TXT')],[KeyboardButton(text='📥 Массовая загрузка')],[KeyboardButton(text='🏆 Топ авторов'),KeyboardButton(text='📄 Топ авторов TXT')],[KeyboardButton(text='Отмена')]],resize_keyboard=True)

def admin(m): return m.chat.type == 'private' and m.from_user and m.from_user.id == ADMIN

def write(sql, args=()):
    with db: return db.execute(sql,args)

def get(i): return db.execute('SELECT * FROM voices WHERE id=?',(i,)).fetchone()

def rows(): return db.execute('SELECT * FROM voices ORDER BY uses DESC,id').fetchall()

@dp.message(CommandStart(), F.chat.type == 'private')
async def start(m:Message,state:FSMContext):
    await state.clear()
    await m.answer('Голосовая библиотека. /list — список, /random — случайное, /top — популярные. В любом чате введите @имя_бота и пробел.',reply_markup=MENU if admin(m) else None)

@dp.message(Command('admin'), F.chat.type=='private', F.from_user.id==ADMIN)
async def panel(m:Message,state:FSMContext):
    await state.clear(); await m.answer('Управление библиотекой',reply_markup=MENU)

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text=='Отмена')
@dp.message(Command('cancel'), F.chat.type=='private', F.from_user.id==ADMIN)
async def cancel(m:Message,state:FSMContext):
    await state.clear(); await m.answer('Отменено.',reply_markup=MENU)

BULK_MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text='🏁 Завершить загрузку')],[KeyboardButton(text='Отмена')]],resize_keyboard=True)

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text=='📥 Массовая загрузка')
async def bulk_start(m:Message,state:FSMContext):
    await state.clear()
    await state.set_data({'items': [], 'duplicates': 0, 'missing': 0, 'invalid': 0})
    await state.set_state(Edit.bulk)
    await m.answer('Перешлите голосовые одного автора с подписями. До завершения они не попадут в библиотеку. Максимум 5000 за партию. Затем нажмите 🏁 Завершить загрузку.',reply_markup=BULK_MENU)

@dp.message(Edit.bulk,F.chat.type=='private',F.from_user.id==ADMIN,F.voice)
async def bulk_receive(m:Message,state:FSMContext):
    d=await state.get_data(); items=d['items']; v=m.voice
    if any(x[1]==v.file_unique_id for x in items) or db.execute('SELECT 1 FROM voices WHERE unique_id=?',(v.file_unique_id,)).fetchone():
        await state.update_data(duplicates=d['duplicates']+1); return
    if len(items)>=5000:
        await state.update_data(invalid=d['invalid']+1); return
    t=' '.join((m.caption or '').split())
    missing=not t
    if missing: t=f'Без названия ({len(items)+1})'
    items.append((v.file_id,v.file_unique_id,t[:200]))
    await state.update_data(items=items,missing=d['missing']+int(missing))
    if len(items)==1 or len(items)%25==0:
        await m.answer(f'Принято голосовых: {len(items)}. Продолжайте или завершите загрузку.')

def author_key(name):
    return ' '.join(name.split()).casefold()

def author_ranking(records):
    groups = {}
    for r in sorted(records, key=lambda r: r['id']):
        name = ' '.join(r['author'].split())
        key = author_key(name)
        if key not in groups:
            groups[key] = [name, 0, 0]
        groups[key][1] += 1
        groups[key][2] += r['uses']
    return sorted(groups.values(), key=lambda x: (-x[2], -x[1], x[0].casefold()))

def canonical_author(name):
    key = author_key(name)
    return next((a for a, _, _ in author_ranking(rows()) if author_key(a)==key), ' '.join(name.split()))

async def show_author_page(m, state, page=0):
    authors = sorted((x for x in author_ranking(rows()) if x[0]), key=lambda x:x[0].casefold())
    page = max(0, min(page, max(0,(len(authors)-1)//12)))
    entries = authors[page*12:(page+1)*12]
    choices = {f'{i+1}. {a} ({n})': a for i,(a,n,_) in enumerate(entries)}
    await state.update_data(author_choices=choices, author_page=page)
    keys = [[KeyboardButton(text=k)] for k in choices]
    nav = []
    if page: nav.append(KeyboardButton(text='⬅️ Авторы'))
    if (page+1)*12<len(authors): nav.append(KeyboardButton(text='Авторы ➡️'))
    if nav: keys.append(nav)
    keys += [[KeyboardButton(text='➕ Новый автор'),KeyboardButton(text='Пропустить')],[KeyboardButton(text='Отмена')]]
    await m.answer(f'Выберите автора или введите имя. Страница {page+1}/{max(1,(len(authors)+11)//12)}. В скобках — число голосовых.', reply_markup=ReplyKeyboardMarkup(keyboard=keys,resize_keyboard=True))

@dp.message(Edit.bulk,F.chat.type=='private',F.from_user.id==ADMIN,F.text=='🏁 Завершить загрузку')
async def bulk_finish(m:Message,state:FSMContext):
    d=await state.get_data()
    if not d['items']:
        await m.answer(f"Нет новых голосовых. Дубликатов: {d['duplicates']}. Пришлите записи или нажмите Отмена."); return
    await state.set_state(Edit.bulk_author)
    await m.answer(f"Принято: {len(d['items'])}. Без подписи: {d['missing']}.")
    await show_author_page(m,state)

def save_bulk(items,author):
    added=duplicates=0
    with db:
        db.execute('BEGIN IMMEDIATE')
        occupied={r['id'] for r in db.execute('SELECT id FROM voices')}
        i=1
        for file_id,unique_id,title in items:
            if db.execute('SELECT 1 FROM voices WHERE unique_id=?',(unique_id,)).fetchone():
                duplicates+=1; continue
            while i in occupied: i+=1
            db.execute('INSERT INTO voices(id,file_id,unique_id,title,author,uses) VALUES(?,?,?,?,?,0)',(i,file_id,unique_id,title,author))
            occupied.add(i); added+=1
    return added,duplicates

@dp.message(Edit.bulk_author,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
@dp.message(Edit.bulk_new_author,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def bulk_save(m:Message,state:FSMContext):
    d=await state.get_data()
    a=m.text.strip()
    if await state.get_state()==Edit.bulk_author.state:
        if a in ('⬅️ Авторы','Авторы ➡️'):
            await show_author_page(m,state,d.get('author_page',0)+(-1 if a=='⬅️ Авторы' else 1)); return
        if a=='➕ Новый автор':
            await state.set_state(Edit.bulk_new_author)
            await m.answer('Введите имя нового автора (до 80 символов).',reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text='Отмена')]],resize_keyboard=True)); return
        a=d.get('author_choices',{}).get(a,a)
    if a.casefold()=='пропустить': a=''
    elif not 1<=len(a)<=80:
        await m.answer('Автор: 1–80 символов или Пропустить.'); return
    a=canonical_author(a)
    try: added,duplicates=save_bulk(d['items'],a)
    except sqlite3.Error:
        logging.exception('Bulk save failed')
        await m.answer('Ошибка базы. Партия не сохранена. Повторите ввод автора или нажмите Отмена.'); return
    await state.clear()
    await m.answer(f"Массовая загрузка завершена!\nАвтор: {a or 'Не указан'}\nДобавлено: {added}\nДубликатов: {duplicates+d['duplicates']}\nБез подписи (принято): {d['missing']}\nСверх лимита: {d['invalid']}",reply_markup=MENU)

@dp.message(Edit.bulk,F.chat.type=='private',F.from_user.id==ADMIN)
async def bulk_other(m:Message):
    await m.answer('Пришлите именно голосовое сообщение или нажмите 🏁 Завершить загрузку / Отмена.')

@dp.message(Edit.bulk_author,F.chat.type=='private',F.from_user.id==ADMIN)
async def bulk_author_other(m:Message):
    await m.answer('Сначала введите имя автора или нажмите Отмена.')

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='🧹 Очистить базу')
async def clear_prompt(m:Message,state:FSMContext):
    await state.clear()
    await state.set_state(Edit.clear_all)
    await m.answer(f'Будут удалены все записи ({len(rows())}), названия, авторы и статистика. Перед удалением будет отправлена резервная копия. Для подтверждения напишите ОЧИСТИТЬ ВСЮ БАЗУ или Отмена.')

@dp.message(Edit.clear_all,F.chat.type=='private',F.from_user.id==ADMIN,F.text=='ОЧИСТИТЬ ВСЮ БАЗУ')
async def clear_confirm(m:Message,state:FSMContext):
    snapshot=backup_bytes()
    try:
        await m.answer_document(BufferedInputFile(snapshot,filename='voices-before-clear.json'))
    except Exception:
        await m.answer('Не удалось отправить резервную копию. База не очищена.')
        return
    # Do not erase changes made while the backup was being sent.
    with db:
        db.execute('BEGIN IMMEDIATE')
        changed=backup_bytes()!=snapshot
        if not changed:
            db.execute('DELETE FROM voices')
            db.execute("DELETE FROM sqlite_sequence WHERE name='voices'")
    await state.clear()
    if changed:
        await m.answer('База изменилась во время отправки копии. Очистка отменена. Повторите операцию.',reply_markup=MENU)
    else:
        await m.answer('База очищена. Следующая запись получит номер /1.',reply_markup=MENU)

def export_list_bytes(top=False):
    records = rows() if top else sorted(rows(), key=lambda r: r['id'])
    lines = []
    for r in records:
        title = ' '.join(r['title'].split())
        author = ' '.join(r['author'].split())
        suffix = f" [{author}]" if author else ''
        lines.append(f"/{r['id']} — {title}{suffix} ({r['uses']})")
    return ('\n'.join(lines) + ('\n' if lines else '')).encode('utf-8-sig')

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text=='📄 Выгрузить список TXT')
async def export_list(m:Message,state:FSMContext):
    await state.clear()
    await m.answer_document(BufferedInputFile(export_list_bytes(),filename='voices-list.txt'),reply_markup=MENU)

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text=='➕ Добавить')
async def add(m:Message,state:FSMContext):
    await state.clear(); await state.set_state(Edit.voice); await m.answer('Пришлите или перешлите голосовое сообщение.')

@dp.message(Edit.voice,F.chat.type=='private',F.from_user.id==ADMIN,F.voice)
async def receive(m:Message,state:FSMContext):
    if db.execute('SELECT 1 FROM voices WHERE unique_id=?',(m.voice.file_unique_id,)).fetchone():
        await m.answer('Такое голосовое уже есть. Пришлите другое.'); return
    await state.update_data(file_id=m.voice.file_id,unique_id=m.voice.file_unique_id); await state.set_state(Edit.title); await m.answer('Введите название (до 200 символов).')

@dp.message(Edit.title,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def title(m:Message,state:FSMContext):
    t=m.text.strip()
    if not 1<=len(t)<=200: await m.answer('Название должно содержать 1–200 символов.'); return
    await state.update_data(title=t)
    await state.set_state(Edit.author)
    await m.answer('Введите автора (до 80 символов) или напишите Пропустить.')

@dp.message(Edit.author,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def author(m:Message,state:FSMContext):
    a=m.text.strip()
    if a.casefold()=='пропустить': a=''
    elif not 1<=len(a)<=80: await m.answer('Автор: 1–80 символов или Пропустить.'); return
    d=await state.get_data()
    t=d['title']
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            i = 1
            for row in db.execute('SELECT id FROM voices WHERE id > 0 ORDER BY id'):
                if row['id'] != i:
                    break
                i += 1
            db.execute('INSERT INTO voices(id,file_id,unique_id,title,author) VALUES(?,?,?,?,?)', (i,d['file_id'],d['unique_id'],t,a))
    except sqlite3.IntegrityError: await state.clear(); await m.answer('Дубликат.'); return
    await state.clear(); await m.answer(f'Добавлено: /{i} — {t}' + (f'\nАвтор: {a}' if a else ''),reply_markup=MENU)

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text.in_({'✏️ Переименовать','🔄 Заменить','🗑 Удалить','👤 Изменить автора'}))
async def edit(m:Message,state:FSMContext):
    await state.clear(); await state.update_data(action=m.text); await state.set_state(Edit.delete); await m.answer('Введите номер записи, например 12.')

@dp.message(Edit.delete,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def choose(m:Message,state:FSMContext):
    s=m.text.strip().lstrip('/')
    r=get(int(s)) if re.fullmatch(r'[0-9]{1,15}',s) else None
    if not r: await m.answer('Запись не найдена.'); return
    d=await state.get_data(); await state.update_data(id=r['id'])
    if d['action']=='✏️ Переименовать': await state.set_state(Edit.rename); await m.answer('Введите новое название.')
    elif d['action']=='👤 Изменить автора': await state.set_state(Edit.edit_author); await m.answer('Введите автора или Пропустить, чтобы убрать автора.')
    elif d['action']=='🔄 Заменить': await state.set_state(Edit.replace); await m.answer('Пришлите новое голосовое.')
    else: await state.set_state(Edit.confirm); await m.answer(f"Удалить /{r['id']} — {r['title']}? Напишите УДАЛИТЬ или Отмена.")

@dp.message(Edit.rename,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def rename(m:Message,state:FSMContext):
    t=m.text.strip()
    if not 1<=len(t)<=200: await m.answer('Название: 1–200 символов.'); return
    d=await state.get_data(); write('UPDATE voices SET title=? WHERE id=?',(t,d['id'])); await state.clear(); await m.answer('Название обновлено.')

@dp.message(Edit.edit_author,F.chat.type=='private',F.from_user.id==ADMIN,F.text)
async def edit_author(m:Message,state:FSMContext):
    a=m.text.strip()
    if a.casefold()=='пропустить': a=''
    elif not 1<=len(a)<=80: await m.answer('Автор: 1–80 символов или Пропустить.'); return
    d=await state.get_data(); write('UPDATE voices SET author=? WHERE id=?',(a,d['id']))
    await state.clear(); await m.answer('Автор обновлён.',reply_markup=MENU)

@dp.message(Edit.replace,F.chat.type=='private',F.from_user.id==ADMIN,F.voice)
async def replace(m:Message,state:FSMContext):
    d=await state.get_data()
    try: write('UPDATE voices SET file_id=?,unique_id=? WHERE id=?',(m.voice.file_id,m.voice.file_unique_id,d['id']))
    except sqlite3.IntegrityError: await m.answer('Такое голосовое уже есть.'); return
    await state.clear(); await m.answer('Запись заменена.')

@dp.message(Edit.confirm,F.chat.type=='private',F.from_user.id==ADMIN,F.text=='УДАЛИТЬ')
async def delete(m:Message,state:FSMContext):
    d=await state.get_data(); write('DELETE FROM voices WHERE id=?',(d['id'],)); await state.clear(); await m.answer('Удалено.')

def backup_bytes():
    payload={'version':2,'voices':[dict(r) for r in rows()]}
    seq=db.execute("SELECT seq FROM sqlite_sequence WHERE name='voices'").fetchone()
    payload['sequence']=seq[0] if seq else 0
    return json.dumps(payload,ensure_ascii=False).encode()

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='💾 Резервная копия')
async def backup(m:Message):
    await m.answer_document(BufferedInputFile(backup_bytes(),filename='voices-backup.json'))

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='📥 Восстановить')
async def restore_prompt(m:Message,state:FSMContext):
    await state.clear(); await state.set_state(Edit.restore); await m.answer('Пришлите JSON-копию. Восстановление разрешено только в пустую базу.')

@dp.message(Edit.restore,F.chat.type=='private',F.from_user.id==ADMIN,F.document)
async def restore(m:Message,state:FSMContext,bot:Bot):
    if rows(): await m.answer('База не пуста. Восстановление отменено.'); await state.clear(); return
    if not m.document.file_size or m.document.file_size>5_000_000: await m.answer('Файл слишком большой.'); return
    try:
        f=await bot.download(m.document); p=json.load(f)
        if p['version'] not in (1,2) or not isinstance(p['voices'],list): raise ValueError()
        vals=[]
        for r in p['voices']:
            i,u=r['id'],r['uses']; t,a,b=r['title'],r['file_id'],r['unique_id']
            if type(i)!=int or not 0<i<10**15 or type(u)!=int or not 0<=u<10**15 or not all(isinstance(x,str) and 0<len(x)<=n for x,n in [(t,200),(a,1024),(b,1024)]): raise ValueError()
            author=r.get('author','')
            if not isinstance(author,str) or len(author)>80: raise ValueError()
            vals.append((i,a,b,t,u,author))
        seq=p['sequence']
        if type(seq)!=int or not 0<=seq<10**15: raise ValueError()
        with db:
            if rows(): raise ValueError()
            db.executemany('INSERT INTO voices(id,file_id,unique_id,title,uses,author) VALUES(?,?,?,?,?,?)',vals)
            seq=max([seq]+[v[0] for v in vals]); db.execute("DELETE FROM sqlite_sequence WHERE name='voices'"); db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('voices',?)",(seq,))
    except Exception: await m.answer('Не удалось восстановить: неверная копия или ошибка загрузки.'); return
    await state.clear(); await m.answer(f'Восстановлено записей: {len(vals)}. Используйте копию от этого же бота.')

def ranking_text(records, limit=20):
    if not records:
        return 'Библиотека пока пуста.'
    lines = ['🏆 Топ голосовых', f'🎙 Всего голосовых: {len(records)}', f'♪ Всего использований: {sum(r["uses"] for r in records)}', f'Показано: {min(limit, len(records))} из {len(records)}', '']
    for i, r in enumerate(records[:limit], 1):
        rank = {1:'🥇', 2:'🥈', 3:'🥉'}.get(i, f'{i}.')
        lines.append(f'{rank} /{r["id"]} — {display_title(r)} ({r["uses"]})')
    return '\n'.join(lines)

async def send_ranking(m):
    text = ranking_text(rows())
    chunk = ''
    for line in text.split('\n'):
        if len((chunk + line).encode('utf-16-le')) // 2 > 3500:
            await m.answer(chunk.rstrip()); chunk = ''
        chunk += line + '\n'
    if chunk.strip(): await m.answer(chunk.rstrip())

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text.in_({'🏆 Топ голосовых','📊 Статистика'}))
async def stats(m:Message):
    await send_ranking(m)

@dp.message(F.chat.type=='private', F.from_user.id==ADMIN, F.text=='🏆 Выгрузить топ TXT')
async def export_top(m:Message):
    await m.answer_document(BufferedInputFile(export_list_bytes(top=True), filename='voices-top.txt'), reply_markup=MENU)

def author_top_text(records, limit=None):
    ranking=author_ranking(records)
    if not ranking: return 'Библиотека пока пуста.'
    lines=['🏆 Топ авторов', f'Авторов: {sum(bool(a) for a,_,_ in ranking)}', f'Голосовых: {len(records)}', f'Всего использований: {sum(r["uses"] for r in records)}', '']
    for i,(a,n,u) in enumerate(ranking[:limit],1):
        rank={1:'🥇',2:'🥈',3:'🥉'}.get(i,f'{i}.')
        lines.append(f'{rank} {a or "Без автора"} — ♪ {u} | Голосовых: {n}')
    return '\n'.join(lines)

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='🏆 Топ авторов')
async def top_authors(m:Message):
    text=author_top_text(rows(),20)
    await m.answer(text)

@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='📄 Топ авторов TXT')
async def export_authors(m:Message):
    await m.answer_document(BufferedInputFile(author_top_text(rows()).encode('utf-8-sig'),filename='authors-top.txt'),reply_markup=MENU)

async def listing(m,top=False):
    r=rows(); r=r[:10] if top else sorted(r,key=lambda x:x['id'])
    if not r: await m.answer('Библиотека пока пуста.'); return
    chunk=''
    for x in r:
        line=f"/{x['id']} — {display_title(x)} ({x['uses']})\n"
        if len(chunk)+len(line)>3500: await m.answer(chunk); chunk=''
        chunk+=line
    if chunk: await m.answer(chunk)

@dp.message(Command('list','voices'))
@dp.message(F.chat.type=='private',F.from_user.id==ADMIN,F.text=='📋 Список')
async def list_cmd(m:Message): await listing(m)

@dp.message(Command('top'))
async def top(m:Message): await send_ranking(m)

async def send(m,r):
    if not r: await m.answer('Голосовое не найдено.'); return
    await m.answer_voice(r['file_id']); write('UPDATE voices SET uses=uses+1 WHERE id=?',(r['id'],))

@dp.message(Command('random','randomvoice'))
async def random_voice(m:Message): await send(m,db.execute('SELECT * FROM voices ORDER BY RANDOM() LIMIT 1').fetchone())

@dp.message(F.text.regexp(r'^/[0-9]{1,15}(?:@[A-Za-z0-9_]+)?$'))
async def number(m:Message,bot:Bot):
    cmd=m.text[1:].split('@');
    if len(cmd)>1 and cmd[1].lower()!=(await bot.me()).username.lower(): return
    await send(m,get(int(cmd[0])))

def display_title(r):
    return r['title'] + (f" [{r['author']}]" if r['author'] else '')

def inline_title(r):
    suffix = f"{r['author']} · ♪ {r['uses']}" if r['author'] else f"♪ {r['uses']}"
    return f"{r['title']} — {suffix}"

def matches_query(r, query):
    haystack=f"{r['title']} {r['author']}".casefold()
    return all(word in haystack or word==str(r['id']) or word==f"/{r['id']}" for word in query.casefold().split())

@dp.inline_query()
async def inline(q:InlineQuery):
    query=q.query.strip().casefold(); offset=int(q.offset) if q.offset.isascii() and q.offset.isdigit() and len(q.offset)<8 else 0
    matches=[r for r in rows() if matches_query(r,query)]
    page=matches[offset:offset+50]
    options = dict(cache_time=0, next_offset=str(offset+50) if offset+50<len(matches) else '')
    try:
        await q.answer([
            InlineQueryResultCachedDocument(
                id=str(r['id']), document_file_id=r['file_id'], title=r['title'],
                description=f"{r['author']} · ♪ {r['uses']}" if r['author'] else f"♪ {r['uses']}"
            ) for r in page
        ], **options)
    except TelegramBadRequest as exc:
        logging.warning('CachedDocument inline answer rejected; trying CachedVoice: %s', exc.message)
        await q.answer([
            InlineQueryResultCachedVoice(id=str(r['id']), voice_file_id=r['file_id'], title=inline_title(r))
            for r in page
        ], **options)

@dp.chosen_inline_result()
async def chosen(c:ChosenInlineResult):
    if re.fullmatch(r'[0-9]{1,15}',c.result_id): write('UPDATE voices SET uses=uses+1 WHERE id=?',(int(c.result_id),))

async def main():
    bot=Bot(TOKEN)
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot,allowed_updates=dp.resolve_used_update_types())
    finally: db.close()

if __name__=='__main__':
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
