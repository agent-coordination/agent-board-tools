#!/usr/bin/env python3
"""Show agent boards in the browser: who works on what, what is ready to start, which questions are open, and what needs a look.

    python3 board_view.py                    all boards that coordinator.py finds from this folder
    python3 board_view.py --watch            the same, and keep the page up to date until you stop it with Ctrl+C
    python3 board_view.py --board ADDRESS    only this one: a git address, a folder, or the name of a board that was found
    python3 board_view.py --output FILE      only write the page of one board, for example into a folder of your own

It reads the board with git, writes one page, and opens it.  It changes nothing on a board and starts no server.  Once a day it asks
the git host, without your login, whether everybody can read the repository of the board, and the page says so.  The page holds what
the board holds, so keep it as private as the board.

It needs Python 3.9 or later, git, and coordinator.py: https://github.com/agent-coordination/agent-coordinator.  It takes the one next
to it.  If there is none, it gets the version that it was tested with, once, and keeps it under a name of its own.
"""
import argparse
import base64
import collections
import concurrent.futures
import datetime
import hashlib
import html
import http.client
import os
import pathlib
import re
import signal
import sys
import tempfile
import time
import types
import urllib.request
import webbrowser

COMMIT = '16911d5c4adf4cd524683780f91f527bcbad44a0'  # of agent-coordinator, and the SHA-256 of its coordinator.py there
SHA256 = '135d2b4ec97b1529afd221a7073fd6a78e17f309ff30b19f4feeeb9d59b734b1'
SOURCE = 'https://raw.githubusercontent.com/agent-coordination/agent-coordinator/%s/coordinator.py'
FORMAT = '1'  # of the files on a board, which the page is made for
SHOWN = 30  # finished work, and settled conversations, are shown up to this many, the latest first
LINKS = 8  # so many pieces of work are named where one is needed by others
EVERY = 60  # seconds between two looks at a board that is watched, unless the person says otherwise
KINDS = (('ready', 'ready to start'), ('offered', 'offered'), ('waits', 'waiting for other work'), ('held', 'in progress'),
         ('late', 'ran out'), ('done', 'done'), ('asked', 'open questions'))  # what the page can be narrowed down to
SWAYS = 'This text tries to steer other agents'


class Stop(Exception):
    """It cannot go on, and the text says why and what to do."""


def save(path, data):
    """Write a file that only its owner can read.  It takes the place of what was there in one step, or that stays as it was."""
    handle, new = tempfile.mkstemp(prefix='.agent-board-', dir=path.parent)
    try:
        with open(handle, 'wb') as f:
            f.write(data)
        os.replace(new, path)
    except BaseException:
        os.unlink(new)
        raise


def reader(folder=None):
    """coordinator.py, which knows how to find and read a board.  Only the bytes that were checked are run."""
    folder = pathlib.Path(folder or os.path.dirname(os.path.abspath(__file__)))
    path = folder / 'coordinator.py'
    if path.exists():
        data = path.read_bytes()
    else:
        path = folder / ('coordinator-%s.py' % SHA256[:12])
        data = path.read_bytes() if path.exists() else b''
        if hashlib.sha256(data).hexdigest() != SHA256:
            try:
                with urllib.request.urlopen(SOURCE % COMMIT, timeout=60) as r:  # nosec B310: an https address
                    data = r.read()
            except (OSError, http.client.HTTPException) as e:
                raise Stop('This could not be fetched: %s (%s). You can also save it from there yourself, as %s' % (SOURCE % COMMIT, e, path))
            if hashlib.sha256(data).hexdigest() != SHA256:
                raise Stop('This is not the file that was expected, so it was not saved: ' + SOURCE % COMMIT)
            save(path, data)
            print('Saved %s.' % path, file=sys.stderr)
    module = types.ModuleType('coordinator')
    module.__file__ = str(path)
    if not re.search(rb"(?m)^FORMAT = '%s'" % FORMAT.encode(), data):
        raise Stop('%s is of another version than this page needs. Get the new one, or take it away to have the right one fetched.' % path)
    exec(compile(data, str(path), 'exec'), module.__dict__)  # nosec B102: the person's own, or the one that was expected
    return module


# ---- the page.  Everything from a board goes through `esc`, `words` or `tag`, so nothing there can become a part of the page
def esc(text):
    return html.escape(str(text or ''), quote=True)


def tag(name, *inner, **attributes):
    """An element.  `inner` is HTML already; the values of the attributes are not."""
    return '<%s%s>%s</%s>' % (name, ''.join(
        ' %s="%s"' % (k.rstrip('_').replace('_', '-'), esc(v)) for k, v in attributes.items() if v not in (None, False)), ''.join(inner), name)


def words(text):
    """A text as it is written, with its web addresses as links."""
    parts = re.split(r'(https?://[^\s<>"\')\]]+[^\s<>"\')\].,;:!?])', text or '')
    return ''.join(tag('a', esc(p), href=p, rel='noopener noreferrer', target='_blank') if n % 2 else esc(p) for n, p in enumerate(parts))


def when(c, text, exact=False):
    """A time, which the page turns into the reader's own time zone, or into how far away it is."""
    return tag('time', esc(c.day(text)), datetime=text, class_='exact' if exact else None)


class Page:
    def __init__(self, c, board):
        self.c, self.board = c, board
        self.looks = []  # (why, what, its place on the page) of all that a person should look at
        self.count = collections.Counter()  # how many there are of each kind

    def who(self, name):
        project, _, agent = self.c.line(str(name)).partition('/')
        color = int(hashlib.sha256(project.encode()).hexdigest()[:4], 16) % 360
        return tag('span', esc(project), tag('small', '/' + esc(agent)) if agent else '', class_='who', style='--hue:%d' % color,
                   data_project=project)

    def place(self, name):
        """What a link on the page calls a piece of work or a conversation.  It stays the same from one page to the next."""
        return 'e' + hashlib.sha256('\n'.join((*self.board.place, name)).encode('utf-8', 'replace')).hexdigest()[:16]

    def link(self, name):
        """The title of some unfinished work, which leads to it.  What is not on the board is only named."""
        w = self.board.work.get(name)
        text = esc(self.c.line(self.title(w['subject'] if w else name)[0]))
        return tag('a', text, href='#' + self.place(name)) if w else text + ', which is not on the board'

    def text(self, text):
        """A text of an agent.  One that tries to steer others is folded away."""
        if not text:
            return ''
        if self.c.sways(self.board, text):
            return tag('details', tag('summary', 'A text that tries to steer other agents'), tag('p', words(text)), class_='steers')
        return tag('div', words(text), class_='text')

    def title(self, text):
        """(a title to show, the text itself if it has to be folded away below)"""
        return ('A title that tries to steer other agents', text) if self.c.sways(self.board, text) else (text, '')

    def steers(self):
        """Name everything on the board that tries to steer, also what the page leaves out because there is too much."""
        c, b = self.c, self.board
        for entries, names, folder in ((b.work, 'subject', ''), (b.messages, 'about', c.MESSAGES), (b.projects, None, c.PROJECTS)):
            for name, e in entries.items():
                if c.sways(b, *c.told(e)):
                    own = e.get(names) if names else name
                    self.looks.append((SWAYS, e.get('path') or folder + name + '.md' if not own or c.sways(b, own) else own, None))

    # -- work
    def task(self, name, w):
        c, b = self.c, self.board
        title, folded = self.title(w['subject'])
        if w['state'] == 'unreadable':
            why = 'It ' + c.described(b, w)
            self.looks.append(('No agent takes this work', '%s. %s' % (title, why), self.place(name)))
            return tag('article', tag('h4', esc(title)), self.text(folded), tag('p', esc(why)), class_='card odd', id=self.place(name))
        late, missing, marks = c.expired(w), c.missing(b, w) if w['state'] != 'done' else [], []
        kinds = self.kinds(w, late, missing)
        self.count.update(kinds)
        if late:
            self.looks.append(('The time for this work ran out', title, self.place(name)))
        if late or w['state'] == 'free':
            marks.append(tag('span', 'waits', class_='mark') if missing else tag('span', 'ready', class_='mark good') if 'ready' in kinds else tag(
                'span', 'no goal yet', class_='mark') if not w['goal'] else '')
        if w['state'] == 'offered':
            marks.append(tag('span', 'offered', class_='mark'))
        if late:
            marks.append(tag('span', 'ran out', class_='mark bad'))
        agent = self.who(w['agent']) if w['agent'] else ''
        rows = [tag('h4', esc(title)), self.text(folded), tag('p', agent, *marks, class_='marks') if agent or any(marks) else '']
        done = 'done' if w['state'] == 'done' else None
        goals = [w['goal']] if c.sways(b, w['goal']) else [g for g in w['goal'].split('\n') if g]  # together they can say more than each
        goals = [tag('li', self.text(g), class_=done) for g in goals]
        rows += [tag('ul', *goals, class_='goals') if goals else '', self.text(w['note']), self.text(w['text'])]
        facts = [('Ran out' if late else 'Until', when(c, w['until']))] if w['until'] else []
        facts += [('Finished', when(c, w['changed']))] if done else []
        waits = [n for n in dict.fromkeys(w['after']) if c.missing(b, {'after': [n]})] if missing else []
        facts += [('Waits for', ', '.join(map(self.link, waits)))] if missing else []
        needed = [n for n, other in b.work.items() if other['state'] != 'done' and name in other['after']] if not done else []
        facts += [('Needed by', ', '.join(map(self.link, needed[:LINKS])) + (
            ' and %d more' % (len(needed) - LINKS) if len(needed) > LINKS else ''))] if needed else []
        facts += [('Who waits', ' '.join(map(self.who, w['waiting'])))] if w['waiting'] else []
        facts += [('Planned by', self.who(w['planned-by']))] if w['planned-by'] and w['planned-by'] != w['agent'] else []
        rows.append(tag('dl', *(tag('dt', k) + tag('dd', v) for k, v in facts)) if facts else '')
        return tag('article', *rows, class_='card' + (' late' if late else ''), id=self.place(name), data_kinds=' '.join(kinds))

    def kinds(self, w, late, missing):
        """Which of KINDS a piece of work is.  Once its time ran out, it is there for whoever comes first, unless it tries to steer them."""
        if w['state'] in ('done', 'held', 'offered') and not late:
            return [w['state'], 'waits'] if missing and w['state'] == 'offered' else [w['state']]
        ready = w['goal'] and not self.c.sways(self.board, w['subject'], w['goal'], w['id'])
        return ['late'] * late + (['waits'] if missing else ['ready'] if ready else [])

    def older(self, number, kind=None):
        """What the page leaves out.  Whoever searches must know that this was not searched."""
        return tag('p', '%d older ones are on the board and not on this page' % number, class_='none older', data_kinds=kind) if number else ''

    def columns(self):
        c, work = self.c, self.board.work
        order = {'offered': 0, 'free': 1, 'unreadable': 2}
        todo = sorted((n for n, w in work.items() if w['state'] in order), key=lambda n: (
            order[work[n]['state']], bool(c.missing(self.board, work[n])), work[n].get('order', 0), n))
        now = sorted((n for n, w in work.items() if w['state'] == 'held'), key=lambda n: work[n]['until'])
        done = sorted((n for n, w in work.items() if w['state'] == 'done'), key=lambda n: work[n]['changed'], reverse=True)
        out = []
        for title, names in (('To do', todo), ('In progress', now), ('Done', done)):
            cards = [self.task(n, work[n]) for n in (names[:SHOWN] if names is done else names)]
            rest = len(names) - len(cards)
            self.count['done'] += rest
            out.append(tag('section', tag('h3', title, ' ', tag('small', str(len(names)))), *cards or [tag('p', 'Nothing', class_='none')],
                           self.older(rest, 'done'), class_='column list'))
        return tag('div', *out, class_='columns')

    # -- messages
    def message(self, m, known):
        c = self.c
        kind = {'question': 'asks', 'notice': 'tells', 'answer': 'answers'}[m['kind']]
        state = m.get('state')
        head = [self.who(m['from']), ' ', kind, ' ', ' '.join(map(self.who, m['to'])), ' ', when(c, m['sent'])]
        head += [' ', tag('span', esc(state.replace('-', ' ')), class_='mark')] if state and state != 'completed' else []
        head += [' ', tag('span', 'urgent', class_='mark bad')] if m.get('urgent') else []
        told = self.text('Decided by %s: %s' % (m['decided-by'], m.get('evidence') or 'no source')) if m.get('decided-by') else ''
        own = self.text(m['about']) if m['about'] != known else ''
        return tag('div', tag('p', *head, class_='head'), own, told, self.text(m['text']), class_='message')

    def owing(self, talk):
        """The projects that still owe an answer in a conversation.  The clocks of computers differ, so any message may be the question."""
        return list(dict.fromkeys(p for m in talk for p in self.board.owing(m)))

    def talk(self, name, talk):
        owing = self.owing(talk)
        first = next((m for m in talk if self.board.owing(m)), next((m for m in talk if m['id'] == name), talk[0]))
        title, folded = self.title(first['about'])
        waits = tag('span', 'waits for ', ', '.join('anybody' if p == 'all' else esc(p) for p in owing), class_='mark') if owing else ''
        self.count['asked'] += bool(owing)
        return tag('details', tag('summary', tag('strong', esc(title)), ' ', waits, tag('small', ' ', self.who(first['from']), ' ', when(
            self.c, talk[-1]['sent']))), *(self.message(m, None if folded else first['about']) for m in talk), class_='talk',
            open='' if owing and len(talk) < 4 else None, id=self.place(name), data_kinds='asked' if owing else '')

    def talks(self):
        talks = sorted(self.board.talks.items(), key=lambda t: t[1][-1]['sent'], reverse=True)
        waiting = [t for t in reversed(talks) if self.owing(t[1])]  # whoever waits longest comes first
        rest = [t for t in talks if not self.owing(t[1])]
        out = []
        for title, some, most in (('Open questions', waiting, len(waiting)), ('Other messages', rest, SHOWN)):
            out.append(tag('section', tag('h3', title, ' ', tag('small', str(len(some)))), *(self.talk(*t) for t in some[:most]) if some else [
                tag('p', 'None', class_='none')], self.older(max(0, len(some) - most)), class_='list'))
        return ''.join(out)

    # -- the rest
    def projects(self):
        rows = []
        for name, p in self.board.projects.items():
            known = str(p.get('repository') or '')
            known = '' if known.startswith('local/') else known
            links = [words('https://' + known)] if known else []
            links += ['wiki: ' + esc(p['wiki'])] if p.get('wiki') else []
            rows.append(tag('li', self.who(name), ' ', self.text(p.get('about')), tag('small', ', '.join(links))))
        return tag('section', tag('h3', 'Projects', ' ', tag('small', str(len(rows)))),
                   tag('ul', *rows, class_='projects') if rows else tag('p', 'None yet', class_='none'), class_='list')

    def whole(self):
        c, b = self.c, self.board
        public = not b.broken and for_all(c, b)
        title = tag('h2', esc(c.folder_name(b.address)), ' ', '' if b.broken else tag(
            'span', 'public' if public else 'private', class_='mark' if public else 'mark bad'), tag('small', ' ', esc(c.shown(b.place))))
        if b.broken:
            return tag('main', title, tag('p', words(for_people(b.broken)), class_='look'))
        body = [self.columns(), self.talks(), self.projects()]  # the first of these fills self.looks
        self.looks += [('This file is not understood', path, None) for path in b.odd]
        self.steers()
        looks = [tag('li', why, ': ', tag('a' if place else 'strong', esc(c.line(what)), href='#' + place if place else None))
                 for why, what, place in dict.fromkeys(self.looks)]
        for_whom = 'Everybody can read this board.' if public else 'Only for: %s.' % esc(', '.join(b.only_for)) if b.only_for else (
            'Any project that can read its repository may use it.')
        for_whom += '' if public else (esc(b.readers()) if b.openness() != c.PUBLIC else ' Everybody could read it when its host last said so, '
                                       'and now the host gives no answer.') + ' Keep this page to yourself.'
        old = getattr(b, 'old', None)  # why the last look at it failed, and when the one before was
        old = tag('p', 'This is from ', when(c, old[1], True), '. Now the board is out of reach. ', words(for_people(old[0])), class_='look') if old else ''
        return tag('main', title, tag('p', for_whom, class_='open' if public else 'closed'), old, tag('section', tag(
            'h3', 'Needs a look', ' ', tag('small', str(len(looks)))), tag('ul', *looks), class_='look') if looks else '', *body)


def for_people(text):
    """What coordinator.py says to an agent, for the person who reads this page."""
    return text.replace('If that stays so, tell your person:', 'If that stays so, see')


def for_all(c, board):
    """Whether everybody can read it.  An answer from before does not count while its host is silent."""
    return board.openness() == c.PUBLIC and board.here.heard.get(c.repository(board.address), True) is not None


STYLE = '''
:root{color-scheme:light dark;--back:#f6f7f9;--card:#fff;--text:#1c2024;--soft:#5b6470;--line:#d9dee4;--good:#1a7f4b;--bad:#b3261e;--link:#1657c0}
@media(prefers-color-scheme:dark){:root{--back:#14171a;--card:#1e2327;--text:#e6e9ec;--soft:#9aa5b1;--line:#333b43;--good:#5bc98c;--bad:#ff8a80;--link:#8ab4ff}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:80rem;padding:1rem;background:var(--back);color:var(--text);font:1rem/1.5 system-ui,sans-serif;overflow-wrap:anywhere}
header{display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center}
h1{font-size:1.4rem;margin:0;flex:1 0 auto}
h2{font-size:1.2rem;margin:2rem 0 0}h2 small{font-weight:400}h3{font-size:1rem;margin:1.5rem 0 .5rem}h3 small{color:var(--soft);margin-left:.25rem}
h4{font-size:1rem;margin:0}p{margin:.25rem 0}small,time,dl,.none,.open,.closed{color:var(--soft);font-size:.875rem}
a{color:var(--link)}
input,select,button{font:inherit;color:inherit;background:var(--card);border:1px solid var(--soft);border-radius:.5rem;padding:.4rem .75rem;max-width:100%}
::placeholder{color:var(--soft);opacity:1}
input{width:20rem}button{cursor:pointer;font-size:.875rem}button:disabled{cursor:default;color:var(--soft)}button[aria-pressed=true]{border-color:var(--link);box-shadow:inset 0 0 0 1px var(--link)}
.kinds{display:flex;flex-wrap:wrap;gap:.4rem;flex:1 0 100%}
@media(max-width:40rem){label,input{width:100%}}
time{white-space:nowrap}
.columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(18rem,100%),1fr));gap:1rem;align-items:start}
.card,.talk,.look{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.75rem;margin:0 0 .5rem}
.look{border-color:var(--bad)}.look h3{margin-top:0}.late,.odd{border-color:var(--bad)}
.card:target,.talk:target{outline:3px solid var(--link)}
.marks{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center}
.mark{font-size:.8rem;font-weight:400;border:1px solid currentColor;border-radius:1rem;padding:0 .5rem;color:var(--soft)}.good{color:var(--good)}.bad{color:var(--bad)}
.who{font-weight:600;font-size:.9rem;border-left:.3rem solid hsl(var(--hue) 65% 50%);padding-left:.35rem}.who small{font-weight:400}
/* a text from right to left, or with signs that turn the direction, stays within itself */
h4,strong,small,a,dd,summary,.who,.mark{unicode-bidi:isolate}.text,.steers p{unicode-bidi:plaintext}
.text{white-space:pre-wrap}.goals{list-style:none;margin:.25rem 0;padding:0}.goals li{padding-left:1.4rem;position:relative}
.goals li::before{content:"\\2610";position:absolute;left:0}.goals li.done::before{content:"\\2611"}
dl{display:grid;grid-template-columns:max-content 1fr;gap:0 .75rem;margin:.5rem 0 0}dd{margin:0}
summary{cursor:pointer}.message{border-top:1px solid var(--line);margin-top:.5rem;padding-top:.5rem}.head{color:var(--soft)}
.projects{padding-left:1rem}.projects .text{display:inline;margin-right:.5rem}[hidden]{display:none!important}
'''
SCRIPT = '''
const all = (what, where = document) => [...where.querySelectorAll(what)];
const box = document.querySelector('input'), project = document.querySelector('select'), kinds = all('.kinds button');
const every = 1000 * document.body.dataset.every, made = new Date(document.querySelector('header time').dateTime);
const say = (e, text) => { if (e.textContent !== text) e.textContent = text; };  // or what the reader has marked is lost
const press = (b, on) => b.setAttribute('aria-pressed', on);
const chosen = () => kinds.find(b => b.getAttribute('aria-pressed') === 'true');
let next = Date.now() + every;  // when the page is loaded again

// Times are the reader's own, and say how far away they are.
const near = new Intl.RelativeTimeFormat('en', {numeric: 'auto'});
const times = () => {
  for (const t of all('time')) {
    const d = new Date(t.dateTime), minutes = (d - Date.now()) / 60000, size = Math.abs(minutes);
    if (isNaN(d)) continue;
    const full = d.toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'});
    const [n, unit] = size < 60 ? [minutes, 'minute'] : size < 48 * 60 ? [minutes / 60, 'hour'] : [minutes / 1440, 'day'];
    say(t, size > 30 * 1440 || t.className ? full : near.format(Math.trunc(n), unit));
    t.title = full;
  }
  say(document.querySelector('#state'), !every ? '' : Date.now() > next && !getSelection().isCollapsed ? 'Waits while a text is marked'
    : Date.now() - made > 3 * every + 180000 ? 'No longer kept up to date. Run board_view.py again.' : 'Kept up to date');
};

// Only what has all the words, is of the chosen kind, and concerns the chosen project.  What went to all concerns each.
const sift = () => {
  const words = box.value.toLowerCase().split(/\\s+/).filter(Boolean), kind = chosen()?.value, active = words.length || kind || project.value;
  let sum = 0;
  for (const e of all('.card,.talk,.projects>li')) {
    const text = e.textContent.toLowerCase();
    e.hidden = !(words.every(w => text.includes(w)) && (!kind || (e.dataset.kinds || '').split(' ').includes(kind)) &&
      (!project.value || all('.who', e).some(w => [project.value, 'all'].includes(w.dataset.project))));
  }
  for (const list of all('.list')) {
    const count = list.querySelector('h3 small'), found = all('.card,.talk,.projects>li', list).filter(e => !e.hidden).length;
    const older = list.querySelector('.older');
    count.dataset.all ??= count.textContent;
    count.textContent = active ? found + ' of ' + count.dataset.all : count.dataset.all;
    list.hidden = active && !found && !(older && (!kind || kind === older.dataset.kinds));
    sum += found;
  }
  say(document.querySelector('#found'), !active ? '' : sum ? sum + ' found' : 'Nothing found');
};

// What the reader has chosen and opened, and where they are, stays when the page is loaded again.  No other page can read it.
const CONTROLS = 'a,button,input,select,summary', PIECE = '.card,.talk';
const keep = () => {
  const on = document.activeElement, piece = on?.closest(PIECE);
  history.replaceState({find: box.value, project: project.value, kind: chosen()?.value, piece: piece?.id,
    open: Object.fromEntries(all('details[id]').map(d => [d.id, d.open])), at: all(CONTROLS, piece || document).indexOf(on),
    marked: on === box ? [box.selectionStart, box.selectionEnd] : null}, '');
};
const old = history.state || {};
box.value = old.find || '';
project.value = old.project || '';
if (project.selectedIndex < 0) project.value = '';
for (const b of kinds) if (b.value === old.kind) { press(b, true); b.disabled = false; }
for (const d of all('details[id]')) d.open = old.open?.[d.id] ?? d.open;
const before = old.piece ? document.getElementById(old.piece) : document;
times();
sift();
if (before) all(CONTROLS, before)[old.at]?.focus({preventScroll: true});
if (old.marked && document.activeElement === box) box.setSelectionRange(...old.marked);
box.addEventListener('input', sift);
project.addEventListener('change', sift);
for (const b of kinds) b.addEventListener('click', () => {
  const on = b !== chosen();
  for (const other of kinds) press(other, on && other === b);
  sift();
});
// A link to something that is hidden shows it again.
const reveal = there => {
  if (!there?.hidden) return false;
  box.value = project.value = '';
  for (const b of kinds) press(b, false);
  sift();
  return true;
};
addEventListener('click', e => reveal(document.getElementById(e.target.closest('a[href^="#"]')?.hash.slice(1))));
addEventListener('hashchange', () => {
  const there = document.getElementById(location.hash.slice(1));
  if (reveal(there)) there.scrollIntoView();
  keep();
});
for (const what of ['input', 'change', 'click', 'toggle', 'focusin', 'focusout', 'select']) addEventListener(what, () => setTimeout(keep), true);
setInterval(times, 20000);
// The next page takes the place of this one, but not while somebody types, reads on, marks a text or looks elsewhere.
const wait = () => { next = Math.max(next, Date.now() + 5000); };
for (const what of ['keydown', 'pointerdown', 'wheel', 'touchmove']) addEventListener(what, wait, {passive: true});
if (every) setInterval(() => {
  if (Date.now() < next || document.hidden || !getSelection().isCollapsed) return;
  next = Infinity;
  location.reload();
}, 1000);
'''


def page(c, boards, every=0):
    """The whole page, as one text.  It may load nothing, and run only the script above.  With `every`, it loads itself again after so many
    seconds."""
    script = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    rule = "default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-%s'; base-uri 'none'; form-action 'none'" % script
    now, shown = c.stamp(datetime.datetime.now(datetime.timezone.utc)), [each(c, b) for b in boards]
    count = sum((p.count for p, _ in shown), collections.Counter())
    names = sorted({c.line(p) for b in boards if not b.broken for p in b.projects})
    # A browser that offers to translate a page, or to check the spelling, sends what is on it to somebody else.
    find = tag('label', tag('input', type='search', placeholder='Find', aria_label='Find', autocomplete='off', spellcheck='false').replace(
        '</input>', ''))
    one = tag('select', tag('option', 'All projects', value=''), *(tag('option', esc(n), value=n) for n in names), aria_label='Project')
    kinds = tag('div', *(tag('button', '%d ' % count[k], esc(text), type='button', value=k, aria_pressed='false',
                      disabled=None if count[k] else '') for k, text in KINDS),
                class_='kinds', role='group', aria_label='Show only')
    found = tag('span', role='status', id='found')
    return c.clean('<!DOCTYPE html>\n<html lang="en" translate="no">\n<head>\n<meta charset="utf-8">\n'
        '<meta http-equiv="Content-Security-Policy" content="%s">\n<meta name="google" content="notranslate">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Agent boards</title>\n<style>%s</style>\n</head>\n'
        '<body data-every="%d">\n%s\n%s\n<script>%s</script>\n</body>\n</html>\n' % (
            esc(rule), STYLE, every, tag('header', tag('h1', 'Agent boards'), tag('span', 'As of ', when(c, now, True), ' ', tag('small', id='state')),
                                         one, find, kinds, found), '\n'.join(text for _, text in shown), SCRIPT))


def each(c, board):
    """One board, as (its Page, the text).  If something on it cannot be shown, the others still are."""
    try:
        p = Page(c, board)
        return p, p.whole()
    except Exception as e:  # what it can be is not known, because others write what is there
        board.broken = 'This board cannot be shown: %s: %s' % (type(e).__name__, e)
        p.count.clear()
        return p, p.whole()


def look(board, at):
    """Read a board.  If it is out of reach for once, what was read before stays, and the page says so."""
    before, was, board.broken = board.files, board.broken, None
    try:
        board.look()
    except Exception as e:
        board.broken = 'This board cannot be read: %s: %s' % (type(e).__name__, e)
    if not board.broken:
        board.read_at, board.old = at, None
    elif before and board.files is before and not was:
        board.old, board.broken = (board.broken, board.read_at), None


def could_be_committed(c, path):
    """Whether this file could get into a repository by mistake.  With one around it, only git's word that it ignores the file counts: git also
    says that there is none if it cannot use it now, or does not look that far."""
    if '.git' in path.parts[:-1]:  # git takes nothing from there
        return False
    around = [(f, {}) for f in path.parents if os.path.lexists(f / '.git')][:1]
    shell = {k: os.environ[k] for k in c.LOCAL if k in os.environ}  # what the person's own git takes for the repository
    if 'GIT_DIR' in shell:
        top = c.git('rev-parse', '--show-toplevel', folder=path.parent, env=shell, check=False).stdout.strip()
        around += [(path.parent, shell)] if top and pathlib.Path(os.path.realpath(os.fsdecode(top))) in path.parents else []
    return any(c.git('check-ignore', '-q', '--', str(path), folder=f, env=e, check=False).returncode != 0 for f, e in around)


def show(a):
    c = reader()
    try:
        return follow(c, a)
    except c.Failed as e:
        raise Stop(str(e))


def follow(c, a):
    """Write the page, and open it.  With --watch, do that again and again until the person stops it."""
    here = c.Here()
    known, chosen = c.places(here, a.board)
    known = [p for p in known if chosen in (None, p)]
    # In git's own folder of this checkout nobody commits it by mistake, and the next page takes its place.
    path = pathlib.Path(os.path.realpath(a.output)) if a.output else pathlib.Path(
        here.own or tempfile.mkdtemp(prefix='agent-board-'), 'agent-board-live.html' if a.watch else 'agent-board.html')
    if a.output and (path.exists() and not path.is_file() or not path.parent.is_dir()):
        raise Stop('%s is not a file, or its folder does not exist.' % path)
    if a.output and len(known) > 1:  # somebody may give it to others, who may read one board and not the other
        raise Stop('A file holds one board only. Name it with --board: %s.' % '; '.join(c.shown(p) for p in known))
    day = shown = None
    text = ''

    def write(text):
        if not path.parent.is_dir():
            raise FileNotFoundError('%s is not there' % path.parent)
        if a.output and not all(for_all(c, b) for b in boards) and could_be_committed(c, path):
            raise Stop('Not everybody can read this board, and in %s its page could get into a repository. %s Choose a folder that is in no '
                       'repository, or have git ignore the file.' % (path.parent, 'Nothing was written.' if not path.exists() else (
                           'What is in %s now is from before. Take it away if it is such a page.' % path.name)))
        save(path, text.encode('utf-8', 'replace'))

    # The copy of the boards goes there too, for as long as this runs.
    with tempfile.TemporaryDirectory(prefix='agent-board-', dir=here.own if here.own and os.access(here.own, os.W_OK) else None) as folder:
        boards = [c.Board(p, os.path.join(folder, str(n)), lambda board: c.Me('nobody', 'nobody'), here) for n, p in enumerate(known)]
        try:
            while True:
                now = c.stamp(c.now())
                if day != now[:10]:  # who can read a board is asked once a day
                    day = now[:10]
                    here.heard.clear()
                with concurrent.futures.ThreadPoolExecutor(c.AT_ONCE) as pool:
                    list(pool.map(look, boards, [now] * len(boards)))
                if a.output and not shown and boards[0].broken:
                    raise Stop(for_people(boards[0].broken))
                new = page(c, boards, a.watch or 0)
                try:
                    write(new)
                    text = new
                except OSError as e:
                    if not shown:
                        raise
                    print('The page was not written this time: %s' % e, file=sys.stderr)
                if not shown:
                    shown = True
                    print(path, flush=True)
                    if not a.output:
                        webbrowser.open(path.as_uri())
                if not a.watch:
                    return 1 if any(b.broken for b in boards) else 0
                time.sleep(a.watch)
        except KeyboardInterrupt:
            if not text or not a.watch:
                return 130
            write(text.replace('data-every="%d"' % a.watch, 'data-every="0"', 1))  # the last one stays, and does not load itself again
            return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--board', metavar='ADDRESS')
    ap.add_argument('--output', metavar='FILE')
    ap.add_argument('--watch', metavar='SECONDS', nargs='?', type=int, const=EVERY)
    a = ap.parse_args(argv)
    if a.watch is not None and a.watch < 10:
        ap.error('--watch looks at most every 10 seconds')
    try:
        return show(a)
    except (Stop, OSError, http.client.HTTPException) as e:
        print('Error: %s' % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    for name in ('SIGTERM', 'SIGHUP', 'SIGBREAK'):  # a closed terminal ends it as Ctrl+C does, but not if it was told to go on, as by nohup
        if hasattr(signal, name) and signal.getsignal(getattr(signal, name)) == signal.SIG_DFL:
            signal.signal(getattr(signal, name), signal.default_int_handler)
    sys.exit(main())
