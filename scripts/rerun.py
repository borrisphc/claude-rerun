"""Re-run the last discussion reply of a Claude Code conversation three times, then continue
from the version the user picks.

(no option)  Three runs on a short input: recent conversation text, the files under discussion,
             the user's message and the text the user's own hooks added to it, if any.
             They never see the rejected reply.
             Writes one Markdown file with the four versions in random order.
--show X     Print version X.
--send X     Fork the conversation just before the user's message, with its full history, and
             send: the user's message + version X + the user's answer, all copied verbatim.

The original transcript is only read.

Exit codes: 0 done, 3 this reply is not suitable for a re-run, 1 error.
"""
import argparse, datetime, json, os, random, re, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOME = Path.home()
CLAUDE = HOME / '.claude'
RUNS = 3
HISTORY_CHARS = 30000
FILES_CHARS = 20000      # files picked automatically, together
NAMED_CHARS = 100000     # one file the user names in the message
MAX_FILES = 3
TIMEOUT = 540
DISCUSSION_MARK = '討論階段，不動作'   # in such a reply, commands only write temporary files
EDIT_TOOLS = {'Edit', 'Write', 'NotebookEdit', 'MultiEdit'}
TEXT_EXT = {'.md', '.txt', '.py', '.js', '.mjs', '.ts', '.tsx', '.jsx', '.html', '.css', '.json',
            '.csv', '.yaml', '.yml', '.sql', '.toml'}
EXTS = TEXT_EXT | {'.pptx', '.pdf'}
SKIP_DIRS = {'node_modules', '.git', '.venv', 'venv', '__pycache__', 'build', 'dist', '_封存', '_回收桶'}
# Commands that write files: shell commands and redirects, then calls inside a script body.
SHELL_WRITE = re.compile(
    r'Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Move-Item|Copy-Item|Rename-Item|SaveCopyAs|SaveAs'
    r'|\bsed\s+(?:-\w+\s+)*-i|(?:^|[\s;&|(])(?:cp|mv|rm|mkdir|touch|rmdir)\s|\bgit\s+(?:commit|add|push|checkout|reset|stash|rm|mv)\b'
    r'|\bnpm\s+(?:i|install|ci|run)\b|\bpip\s+install|\bbash(?:\.exe)?"?\s+\S*deploy\S*|\bnpm\s+run\s+deploy'
    r'|\baws\s+[\w-]+\s+(?:put|create|delete|update|publish|invoke|sync|cp|mv|rm)\b'
    r'|(?<![0-9&=<\-])>{1,2}\s*(?!\s*(?:/dev/null|\$null|&|=|"?\$(?:TMPDIR|TMP|TEMP)\b))["\'\w./~$]')
CODE_WRITE = re.compile(
    r'\.save\(|\.Save\(|write_text\(|write_bytes\(|json\.dump\(|writeFile|shutil\.|os\.(?:remove|rename|replace)'
    r'|\.unlink\(|\.rename\(|open\([^)\n]*[\'"][wa]b?\+?[\'"]')
SECRET = re.compile(r'帳密|金鑰|credential|accesskey|secret|\.env', re.I)


LANG = 'en'      # language of the text the user sees: 'zh' or 'en', set from the conversation


def tr(zh, en):
    return zh if LANG == 'zh' else en


def language(texts):
    """Chinese when the user writes Chinese, also when it is mixed with English terms and paths."""
    s = ''.join(texts)
    han, latin = len(re.findall(r'[\u4e00-\u9fff]', s)), len(re.findall(r'[A-Za-z]', s))
    kana = re.search(r'[\u3040-\u30ff]', s)
    return 'zh' if han and not kana and han * 10 >= latin else 'en'


def stop(msg, code=3):
    print(msg)
    sys.exit(code)


# ---------- transcript ----------

def load_chain(path):
    """The rows of the active branch, oldest first (rewound branches are left out)."""
    rows = []
    for line in path.read_text(encoding='utf-8').split('\n'):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    by_id = {r['uuid']: r for r in rows if r.get('uuid')}
    cur = next((r for r in reversed(rows) if r.get('uuid') and not r.get('isSidechain')
                and r.get('type') in ('user', 'assistant')), None)
    chain, seen = [], set()
    while cur and cur['uuid'] not in seen:
        seen.add(cur['uuid'])
        chain.append(cur)
        cur = by_id.get(cur.get('parentUuid') or cur.get('logicalParentUuid'))
    return rows, chain[::-1]


def parts(row):
    c = (row.get('message') or {}).get('content')
    return [{'type': 'text', 'text': c}] if isinstance(c, str) else (c or [])


def clean(text):
    text = re.sub(r'<(system-reminder|browser_instruction|ide_selection|ide_opened_file)>[\s\S]*?</\1>', '', text)
    text = re.sub(r'</?pasted_content[^>]*>', '', text)
    return text.replace('[Request interrupted by user for tool use]', '').replace('[Request interrupted by user]', '').strip()


def hook_text(a):
    """What a hook added to the user's message. Claude Code keeps it in the transcript, next to the message."""
    if a.get('hookEvent') != 'UserPromptSubmit':
        return ''
    c = a.get('content')
    if a.get('type') == 'hook_additional_context':
        return '\n'.join(c).strip() if isinstance(c, list) else str(c or '').strip()
    if a.get('type') == 'hook_success' and isinstance(c, str) and not c.lstrip().startswith('{'):
        return c.strip()
    return ''


def build_turns(chain):
    turns = []
    for r in chain:
        ps = parts(r)
        if r.get('type') == 'user':
            if r.get('isMeta') or r.get('isCompactSummary') or any(p.get('type') == 'tool_result' for p in ps):
                continue
            raw = '\n'.join(p.get('text', '') for p in ps if p.get('type') == 'text')
            if re.search(r'<local-command-stdout>|<task-notification>', raw):
                continue
            command = '<command-name>' in raw
            text = clean(raw)
            images = sum(p.get('type') == 'image' for p in ps)
            if not text and not images:
                continue
            turns.append({'user': text, 'raw': raw, 'command': command, 'texts': [], 'tools': [],
                          'images': images, 'model': None, 'uuid': r['uuid'], 'added': [], 'answered': False})
        elif r.get('type') == 'attachment' and turns and not turns[-1]['answered']:
            added = hook_text(r.get('attachment') or {})
            if added:
                turns[-1]['added'].append(added)
        elif r.get('type') == 'assistant' and turns:
            t = turns[-1]
            t['answered'] = True
            for p in ps:
                if p.get('type') == 'text' and p['text'].strip():
                    t['texts'].append(p['text'].strip())
                elif p.get('type') == 'tool_use':
                    t['tools'].append((p['name'], p.get('input') or {}))
            m = (r.get('message') or {}).get('model')
            if m and m.startswith('claude'):
                t['model'] = m
    # Picking a version and answering its questions are steps of this skill, not discussion.
    return [t for t in turns if not t['command']
            and not any('rerun.py' in json.dumps(i, ensure_ascii=False) for _, i in t['tools'])]


def is_temp(p):
    return bool(re.search(r'scratchpad|[\\/]te?mp[\\/]', str(p), re.I))


def mentions_project(cmd, root):
    """Whether a command names the project folder or the Claude settings folder."""
    norm = re.sub(r'(?i)\b([a-z]):/', r'/\1/', cmd.replace('\\', '/')).lower()
    home = re.sub(r'(?i)^([a-z]):/', r'/\1/', root.as_posix()).lower()
    return home in norm or '/.claude/' in norm.replace('/.claude/projects/', '/') or '~/.claude' in norm


def writing_part(cmd):
    """The part of a command that writes a file, or None."""
    shell = re.sub(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n[\s\S]*?\n\s*\2(?=\n|$)", r'\3', cmd)   # drop script bodies
    bare = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", lambda m: '"' + re.sub(r'[<>]', ' ', m.group(0)[1:-1]) + '"', shell)
    for pattern, text in ((SHELL_WRITE, bare), (CODE_WRITE, cmd)):
        hit = pattern.search(text)
        if hit:
            return ' '.join(text[max(0, hit.start() - 20):hit.end() + 60].split())
    return None


def writes_in(t, root):
    """Commands of a reply that changed files. Files written only in a temporary folder do not count,
    unless a script from there was then run on the project."""
    cmds = [i.get('command') or '' for n, i in t['tools'] if n in ('Bash', 'PowerShell')]
    hits = [(c, w) for c in cmds for w in [writing_part(c)] if w]
    real = [w for c, w in hits if not is_temp(c) or mentions_project(c, root)]
    if hits and not real:
        real = [' '.join(m.group(0).split())[:80] for c in cmds if is_temp(c) and mentions_project(c, root)
                for m in [re.search(r'\b(?:python|node|bash)\S*\s+[\w./-]+\.(?:py|m?js|sh)\b.*', c)] if m]
    return real


def check_target(t, root):
    if not t['texts']:
        stop(tr('無法重跑：最後一則訊息還沒有回應', 'Cannot rerun: the last message has no reply yet'))
    edited = [str(i.get('file_path') or i.get('notebook_path')) for n, i in t['tools'] if n in EDIT_TOOLS]
    discussion = any(DISCUSSION_MARK in x for x in t['texts'])
    if discussion:
        edited = [e for e in edited if not is_temp(e)]
    if edited:
        stop(tr('無法重跑：上一則回應修改過檔案：', 'Cannot rerun: the last reply changed files: ') + tr('、', ', ').join(dict.fromkeys(edited)))
    wrote = [] if discussion else writes_in(t, root)
    if wrote:
        stop(tr('無法重跑：上一則回應執行過寫入檔案的指令：', 'Cannot rerun: the last reply ran commands that write files: ')
             + tr('；', '; ').join(wrote[:3]))


# ---------- input ----------

def pick_history(turns):
    picked, size = [], 0
    for t in reversed(turns):
        block = tr('【使用者】', '[User]') + f"\n{t['user']}" + ''.join(tr('\n\n【你】\n', '\n\n[You]\n') + x for x in t['texts'])
        if picked and size + len(block) > HISTORY_CHARS:
            break
        picked.append((t, block))
        size += len(block)
    picked.reverse()
    return [t for t, _ in picked], '\n\n'.join(b for _, b in picked)


def index_files(root):
    idx = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith('.') and not SECRET.search(x)]
        for f in files:
            if Path(f).suffix.lower() in EXTS:
                idx.setdefault(f, []).append(Path(d) / f)
    return idx


def series(name):
    """The name without version and date, so versions of one file count as one."""
    s = re.sub(r'[_\- ]?v\d+(\.\d+)*[a-z]?(?=$|[_\-. ])', '', Path(name).stem, flags=re.I)
    return re.sub(r'20\d{6}', '', s).strip('_- ').lower() + Path(name).suffix.lower()


def allowed(p, root):
    try:
        rel = p.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return not (SECRET.search(str(rel)) or is_temp(rel) or p.name.lower().startswith('to_do')
                or p.name == 'CLAUDE.md' or set(rel.parts) & SKIP_DIRS)


def find_files(turns, root):
    idx = index_files(root)
    names = sorted(idx, key=len, reverse=True)
    score, found = {}, {}
    for t in turns:
        for _, inp in t['tools']:
            s = json.dumps(inp, ensure_ascii=False).replace('\\\\', '/').replace('\\', '/')
            for n in names:
                if n.lower().endswith('.pdf') or n not in s or not re.search(r'(?<![\w.\-])' + re.escape(n), s):
                    continue
                cands = [p for p in idx[n] if allowed(p, root)]
                if len(cands) > 1:   # same name in several folders: the path must say which
                    cands = [p for p in cands if f'{p.parent.name}/{n}' in s]
                if len(cands) == 1:
                    k = (str(cands[0].parent), series(n))
                    score[k] = score.get(k, 0) + 1
                    found.setdefault(k, set()).add(cands[0])
    ranked = sorted(score, key=lambda k: -score[k])
    return [(max(found[k], key=lambda p: p.stat().st_mtime), score[k]) for k in ranked if score[k] >= 2]


def named_files(message, root):
    """Files the user names in the message, as a full path or a file name: (files, notes)."""
    ext = '|'.join(sorted(e[1:] for e in EXTS | {'.docx', '.xlsx'}))
    files, notes, rest = [], [], message
    for m in re.finditer(rf'(?<![A-Za-z])[A-Za-z]:[\\/](?!/)[^\n"<>|*?]+?\.(?:{ext})(?![\w.])', message, re.I):
        rest = rest.replace(m.group(0), ' ')
        p = Path(m.group(0))
        files.append(p) if p.is_file() else notes.append(m.group(0) + tr('（找不到檔案）', ' (file not found)'))
    by_name = {}
    for n, ps in index_files(root).items():
        by_name.setdefault(n.lower(), []).extend(ps)
    text = rest.replace('\\', '/').lower()
    for n in sorted(by_name, key=len, reverse=True):
        if n == 'claude.md' or n not in text or not re.search(r'(?<![\w.\-])' + re.escape(n) + r'(?![\w.])', text):
            continue   # CLAUDE.md is loaded anyway
        text = text if len(by_name[n]) > 1 else re.sub(re.escape(n), ' ', text)
        ps = by_name[n]
        if len(ps) > 1:
            ps = [p for p in ps if f'{p.parent.name}/{p.name}'.lower() in text]
        files.append(ps[0]) if len(ps) == 1 else notes.append(
            n + tr(f'（有 {len(by_name[n])} 個同名檔案）', f' ({len(by_name[n])} files have this name)'))
    out = []
    for p in files:
        if SECRET.search(str(p)):
            notes.append(p.name + tr('（可能含帳密，未讀取）', ' (may hold credentials, not read)'))
        elif p.name.lower() != 'claude.md' and p.resolve() not in [x.resolve() for x in out]:
            out.append(p)
    return out, notes


def show(p, root):
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def pack_named(files, root):
    """The named files go in whole; only a very long one is left for the model to read itself."""
    used, left, blocks = [], [], []
    for p in files:
        rel = show(p, root)
        try:
            body = '\n\n'.join(read_file(p))
        except Exception as e:
            left.append(rel + why(e))
            continue
        if not body.strip():
            left.append(rel + tr('（沒有文字內容）', ' (no text)'))
        elif len(body) > NAMED_CHARS:
            left.append(rel + tr(f'（{len(body):,} 字，超過上限）', f' ({len(body):,} characters, over the limit)'))
        else:
            used.append(rel + tr('（訊息中指定）', ' (named in your message)'))
            blocks.append(f'## {rel}' + tr('（使用者指定）', ' (named by the user)') + f'\n\n{body}')
    return used, left, blocks


def why(e):
    """Why a file could not be read."""
    if isinstance(e, ModuleNotFoundError):
        pkg = {'pptx': 'python-pptx'}.get(e.name, e.name)
        return tr(f'（需安裝 {pkg}）', f' (requires {pkg})')
    if isinstance(e, ValueError) and 'unsupported' in str(e):
        return tr('（不支援的格式）', ' (unsupported format)')
    return tr(f'（讀取失敗：{type(e).__name__}）', f' (could not be read: {type(e).__name__})')


def read_file(p):
    if p.suffix.lower() in ('.docx', '.xlsx'):
        raise ValueError('unsupported format')
    if p.suffix.lower() == '.pdf':
        import pymupdf
        with pymupdf.open(str(p)) as d:
            return [tr(f'### 第 {i} 頁', f'### Page {i}') + f'\n{t}' for i, x in enumerate(d, 1) for t in [x.get_text().strip()] if t]
    if p.suffix.lower() != '.pptx':
        return [p.read_text(encoding='utf-8', errors='replace')]
    from pptx import Presentation
    out = []
    for i, s in enumerate(Presentation(str(p)).slides, 1):
        o = []
        for x in s.shapes:
            if x.has_text_frame and x.text_frame.text.strip():
                o.append(x.text_frame.text.replace('\n', ' / '))
            if getattr(x, 'has_table', False) and x.has_table:
                o += [' | '.join(c.text for c in r.cells) for r in x.table.rows]
        n = s.notes_slide.notes_text_frame.text if s.has_notes_slide else ''
        out.append(tr(f'### 第 {i} 頁\n', f'### Slide {i}\n') + '\n'.join(o) + tr('\n[講稿] ', '\n[Notes] ') + n)
    return out


def pack_files(files, root):
    used, left, blocks, room = [], [], [], FILES_CHARS
    for p, _ in files:
        rel = p.relative_to(root).as_posix()
        if len(used) >= MAX_FILES:
            left.append(rel)
            continue
        try:
            pieces = read_file(p)
        except Exception as e:
            left.append(rel + why(e))
            continue
        take = []
        for x in pieces:
            if sum(map(len, take)) + len(x) > room:
                break
            take.append(x)
        if not take:
            left.append(rel + tr('（超過字數上限）', ' (over the size limit)'))
            continue
        body = '\n\n'.join(take)
        room -= len(body)
        note = '' if len(take) == len(pieces) else tr(
            f'（只讀取前 {len(take)} 頁，共 {len(pieces)} 頁）', f' (first {len(take)} of {len(pieces)} pages)')
        used.append(rel + note)
        blocks.append(f'## {rel}{note}\n\n{body}')
    return used, left, '\n\n'.join(blocks)


def build_prompt(files_block, left, history, message, added):
    def section(zh, en, body):
        name = tr(zh, en)
        return f'<{name}>\n{body}\n</{name}>\n\n'

    s = tr('你正在延續一個既有的對話。下面是這個對話的資料，直接寫出你對「使用者最新訊息」的回應。',
           'You are continuing an existing conversation. Its material is below. '
           'Write your reply to the latest user message directly.') + '\n\n'
    if files_block:
        s += section('討論中的檔案', 'files_under_discussion', files_block)
    if left:
        s += tr('其他提到過、沒有放進來的檔案（需要時可以自己讀）：', 'Other files mentioned but not included (read them if needed): ') \
            + tr('、', ', ').join(left[:8]) + '\n\n'
    if history:
        s += section('先前對話', 'earlier_conversation', history)
    s += section('使用者最新訊息', 'latest_user_message', message)
    if added:
        s += section('這一輪的規則', 'rules_for_this_turn', added)
    return s.rstrip('\n') + '\n'


# ---------- runs ----------

def claude_exe():
    w = shutil.which('claude')
    if not w:
        stop(tr('找不到 claude 指令', 'The claude command was not found'), 1)
    exe = Path(w).parent / 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
    return str(exe) if exe.exists() else w


def effort_for(model):
    try:
        s = json.loads((CLAUDE / 'settings.json').read_text(encoding='utf-8'))
    except Exception:
        return 'high'
    return (s.get('modelSettings', {}).get(model) or {}).get('effortLevel') or s.get('effortLevel') or 'high'


def run_once(prompt, root, model):
    cmd = [claude_exe(), '-p', '--model', model, '--effort', effort_for(model),
           '--settings', str(Path(__file__).with_name('run-settings.json')),
           '--tools', 'Read,Grep,Glob', '--disallowedTools', 'Read(**/to_do*)',
           '--no-session-persistence', '--strict-mcp-config', '--output-format', 'json']
    return call(cmd, prompt, root)


def call(cmd, prompt, root):
    try:
        # bytes, because text mode would turn every line break into CRLF on Windows
        r = subprocess.run(cmd, input=prompt.encode('utf-8'), capture_output=True, cwd=root, timeout=TIMEOUT)
        d = json.loads(r.stdout.decode('utf-8'))
        if d.get('is_error') or not (d.get('result') or '').strip():
            return {'error': str(d.get('result') or d.get('subtype'))[:200]}
        return {'text': d['result'].strip(), 'id': d['session_id']}
    except subprocess.TimeoutExpired:
        return {'error': tr(f'超過 {TIMEOUT} 秒未完成', f'not finished within {TIMEOUT} seconds')}
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'[:200]}


# ---------- continue from the picked version ----------

def latest_state(session):
    found = []
    for f in (CLAUDE / 'reruns').glob('*/state.json'):
        st = json.loads(f.read_text(encoding='utf-8'))
        if st['session'] == session:
            found.append((f.parent.name, f.parent, st))
    if not found:
        stop(tr('這個對話還沒有重跑結果，請先輸入 /rerun', 'This conversation has no rerun results yet. Enter /rerun first'))
    return max(found, key=lambda x: x[0])[1:]


def pick(st, letter):
    letter = letter.strip().upper()
    if letter not in st['texts']:
        have = sorted(st['texts'])
        stop(tr(f"沒有版本 {letter}，可選擇：{'、'.join(have)}", f"There is no version {letter}. Choose from: {', '.join(have)}"))
    if letter == st['orig']:
        print('ORIGINAL ' + tr(f'版本 {letter} 是原始版，請在此對話繼續',
                              f'Version {letter} is the original. Continue in this conversation'))
        sys.exit(0)
    return letter


def answers_after(chain, target_uuid, letter, count):
    """The user's own messages after the re-run, verbatim, without the leading choice of version."""
    got, after = [], False
    for r in chain:
        if r['uuid'] == target_uuid:
            after = True
            continue
        ps = parts(r)
        if not after or r.get('type') != 'user' or r.get('isMeta') or r.get('isCompactSummary') \
                or any(p.get('type') == 'tool_result' for p in ps):
            continue
        raw = '\n'.join(p.get('text', '') for p in ps if p.get('type') == 'text')
        if '<command-name>/rerun' in raw:
            m = re.search(r'<command-args>([\s\S]*?)</command-args>', raw)
            if not m or not m.group(1).strip():
                got = []          # a new /rerun starts over
                continue
            raw = m.group(1)
        elif '<command-name>' in raw or '<local-command-stdout>' in raw or '<task-notification>' in raw:
            continue
        # A bare letter counts as the choice only when it stands apart, so "A bit shorter" stays whole.
        named = r'(?:我?選|版本|(?:i\s+)?(?:pick|choose|select)(?:\s+version)?|version|option)\s*'
        text = re.sub(rf'^\s*(?:{named}{letter}(?![A-Za-z0-9])|{letter}(?=\s*(?:$|[^\x00-\x7f]|[,.:;\n])))'
                      r'\s*(?:版本?)?[\s，,、。.:：;；]*', '', clean(raw), flags=re.I).strip()
        if text:
            got.append(text)
    return '\n\n'.join(got[-count:])


def send(args, chain, title, root):
    folder, st = latest_state(args.session)
    global LANG
    LANG = st.get('lang', LANG)      # the results file already exists in this language
    letter = pick(st, args.send)
    answer = answers_after(chain, st['target'], letter, args.messages)
    if not answer:
        stop(tr('尚未收到你對這個版本的意見', 'Your comments on this version are still missing'))
    prompt = '\n\n'.join([st['message'], '______________________', tr('AI給我的回應是:', "Claude's reply:"),
                           st['texts'][letter], '---------------------', tr('我的回應:', 'My response:'), answer]) + '\n'
    sent = folder / (tr('送出_', 'sent_') + f'{letter}.txt')
    sent.write_text(prompt, encoding='utf-8')
    if args.dry_run:
        print('MESSAGE', sent.as_posix())
        return
    name = title + tr(f'（選{letter}）', f' ({letter})')
    cmd = [claude_exe(), '-p', '--model', st['model'], '--effort', effort_for(st['model']),
           '--name', name, '--permission-mode', 'default',
           '--disallowedTools', 'Edit,Write,NotebookEdit', '--strict-mcp-config', '--output-format', 'json']
    if st['fork_at']:
        cmd += ['--resume', args.session, '--fork-session', '--resume-session-at', st['fork_at']]
    r = call(cmd, prompt, str(root))
    if 'error' in r:
        stop(tr(f"新對話建立失敗：{r['error']}。訊息內容已存於 {sent.as_posix()}",
                f"The new conversation could not be created: {r['error']}. The message is saved in {sent.as_posix()}"), 1)
    how = tr(f"- VS Code：在對話清單選擇「{name}」\n- 終端機：執行 `claude --resume {r['id']}`",
             f"- VS Code: choose \"{name}\" in the conversation list\n- Terminal: run `claude --resume {r['id']}`")
    done = tr('新對話已建立', 'New conversation created')
    with open(folder / tr('結果.md', 'result.md'), 'a', encoding='utf-8') as f:
        f.write(f'\n# {done}\n\n{name}\n\n{how}\n')
    print(f"NEW {done}{tr('：', ': ')}{name}\n{how}")


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    a = argparse.ArgumentParser()
    a.add_argument('--session', required=True)
    a.add_argument('--show', metavar='X')
    a.add_argument('--send', metavar='X')
    a.add_argument('--messages', type=int, default=1, help='how many of the latest user messages are the answer')
    a.add_argument('--dry-run', action='store_true', help='write the input only, run nothing')
    args = a.parse_args()

    hits = list((CLAUDE / 'projects').glob(f'*/{args.session}.jsonl'))
    if not hits:
        stop(f'Conversation not found: {args.session}', 1)
    transcript = hits[0]
    rows, chain = load_chain(transcript)
    turns = build_turns(chain)
    global LANG
    LANG = language([t['user'] for t in turns[-5:]])
    title = next((r['customTitle'] for r in reversed(rows) if r.get('customTitle')), None) \
        or next((r['aiTitle'] for r in reversed(rows) if r.get('aiTitle')), None) or tr('這個對話', 'This conversation')
    root = Path(next(r['cwd'] for r in rows if r.get('cwd')))   # later rows may sit in a subfolder
    if args.show:
        st = latest_state(args.session)[1]
        print(st['texts'][pick(st, args.show)])
        return
    if args.send:
        send(args, chain, title, root)
        return
    if not turns:
        stop(tr('無法重跑：這個對話沒有可重跑的回應', 'Cannot rerun: this conversation has no reply to rerun'))
    target = turns[-1]
    check_target(target, root)

    recent, history = pick_history(turns[:-1])
    message = target['user']
    for sel in re.findall(r'<ide_selection>([\s\S]*?)</ide_selection>', target['raw']):
        lines = [x.strip() for x in sel.split('\n')[1:] if x.strip() and 'may or may not be related' not in x]
        if any(x not in message for x in lines):
            message += tr('\n\n（使用者在編輯器選取的內容）\n', '\n\n(Selected by the user in the editor)\n') + '\n'.join(lines)
    named, notes = named_files(message, root)
    n_used, n_left, n_blocks = pack_named(named, root)
    auto = [(p, n) for p, n in find_files(recent + [target], root) if p.resolve() not in [x.resolve() for x in named]]
    a_used, a_left, a_block = pack_files(auto, root)
    used, left = n_used + a_used, n_left + notes + a_left
    files_block = '\n\n'.join(n_blocks + ([a_block] if a_block else []))
    prompt = build_prompt(files_block, left, history, message, '\n\n'.join(target['added']))

    safe = re.sub(r'[\\/:*?"<>|\s]+', '_', title)[:40]
    out = CLAUDE / 'reruns' / f'{datetime.datetime.now():%Y%m%d_%H%M%S}_{safe}'
    out.mkdir(parents=True)
    (out / tr('輸入.txt', 'input.txt')).write_text(prompt, encoding='utf-8')
    if args.dry_run:
        print('INPUT', (out / tr('輸入.txt', 'input.txt')).as_posix(), len(prompt), 'turns', len(recent), 'history', len(history))
        print('lang', LANG, 'used', used, 'left', left, 'hook text', sum(map(len, target['added'])), 'root', root)
        return

    letters = list('ABCD'[:RUNS + 1])
    random.SystemRandom().shuffle(letters)
    orig, rest = letters[0], letters[1:]
    model = target['model'] or 'claude-opus-5-5'
    with ThreadPoolExecutor(RUNS) as ex:
        res = dict(zip(rest, ex.map(lambda k: run_once(prompt, str(root), model), rest)))
    ok = {k: v for k, v in res.items() if 'text' in v}
    if not ok:
        stop(tr('3 次重跑都失敗：', 'All 3 reruns failed: ') + tr('；', '; ').join(v['error'] for v in res.values()), 1)

    # Whole replies, so the user can judge a version by all of it.
    texts = {orig: target['texts'][-1], **{k: v['text'] for k, v in ok.items()}}
    at = next(i for i, r in enumerate(chain) if r['uuid'] == target['uuid'])
    fork_at = next((r['uuid'] for r in reversed(chain[:at]) if r.get('type') == 'assistant'), None)
    (out / 'state.json').write_text(json.dumps(
        {'session': args.session, 'target': target['uuid'], 'fork_at': fork_at, 'model': model,
         'message': message, 'orig': orig, 'texts': texts, 'lang': LANG}, ensure_ascii=False, indent=1), encoding='utf-8')
    sep, colon, none = tr('、', ', '), tr('：', ': '), tr('沒有', 'none')
    md = ['# ' + title + tr('：重跑結果', ': Rerun results'), '', tr('你的訊息：', 'Your message:'), ''] \
        + ['> ' + x for x in message.split('\n')]
    for k in sorted(texts):
        md += ['', '---', '', tr(f'# 版本 {k}', f'# Version {k}'), '', re.sub(r'(?m)^(#+) ', r'#\1 ', texts[k])]
    md += ['', '---', '', tr('# 選擇版本', '# Choose a version'), '',
           tr(f'回到原對話「{title}」，回覆版本代號與意見，例如「B，方向可以，再精簡一點」。',
              f'Return to the original conversation "{title}" and reply with a letter and your comments, '
              'for example "B, good direction, make it shorter".'),
           '', tr('# 讀取的資料', '# Data used'), '',
           tr(f'- 先前對話：最近 {len(recent)} 輪，約 {len(history):,} 字',
              f'- Earlier conversation: last {len(recent)} turns, about {len(history):,} characters'),
           '- ' + tr('已讀取的檔案', 'Files included') + colon + (sep.join(used) or none),
           '- ' + tr('未讀取的檔案', 'Files not included') + colon + (sep.join(left) or none)]
    images = target['images'] + sum(t['images'] for t in recent)
    if images:
        md.append(tr(f'- 未包含的圖片：{images} 張', f'- Images not included: {images}'))
    failed = {k: v for k, v in res.items() if 'error' in v}
    if failed:
        md.append('- ' + tr('失敗的重跑', 'Failed reruns') + colon + '; '.join(f"{k} ({v['error']})" for k, v in failed.items()))
    f = out / tr('結果.md', 'result.md')
    f.write_text('\n'.join(md) + '\n', encoding='utf-8')
    print('RESULT ' + tr(f"[重跑結果]({f.as_posix()})，共 {len(texts)} 個版本：", f"[Rerun results]({f.as_posix()}), {len(texts)} versions: ")
          + sep.join(sorted(texts)))
    print(f.as_posix())
    if failed:
        print('WARNING ' + tr(f'{len(failed)} 次重跑失敗，只有 {len(texts)} 個版本可選',
                              f'{len(failed)} reruns failed, only {len(texts)} versions to choose from'))


if __name__ == '__main__':
    main()
