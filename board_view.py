#!/usr/bin/env python3
"""Show agent boards in the browser: who works on what, what is ready to start, which questions are open, and what needs a look.

    python3 board_view.py                    all boards that coordinator.py finds from this folder
    python3 board_view.py --board ADDRESS    only this one: a git address, a folder, or the name of a board that was found
    python3 board_view.py --output FILE      only write the page, for example into a folder of your own

It reads the board with git, writes one page, and opens it.  It changes nothing on a board and starts no server.  Once a day it asks
the git host, without your login, whether everybody can read the repository of the board, and the page says so.  To see what is new,
run it again.  The page holds what the board holds, so keep it as private as the board.

It needs Python 3.9 or later, git, and coordinator.py: https://github.com/Level5Factory/agent-coordinator.  It takes the one next to
it.  If there is none, it gets the version that it was tested with, once, and keeps it under a name of its own.
"""
import argparse
import base64
import concurrent.futures
import datetime
import hashlib
import html
import http.client
import os
import pathlib
import re
import sys
import tempfile
import types
import urllib.request
import webbrowser

COMMIT = 'COMMIT'  # of agent-coordinator, and the SHA-256 of its coordinator.py there
SHA256 = 'SHA256'
SOURCE = 'https://raw.githubusercontent.com/Level5Factory/agent-coordinator/%s/coordinator.py'
FORMAT = '1'  # of the files on a board, which the page is made for
SHOWN = 30  # finished work, and settled conversations, are shown up to this many, the latest first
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
            with urllib.request.urlopen(SOURCE % COMMIT, timeout=60) as r:  # nosec B310: an https address
                data = r.read()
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


def when(c, text):
    """A time, which the page turns into the reader's own time zone."""
    return tag('time', esc(c.day(text)), datetime=text)


class Page:
    def __init__(self, c, board):
        self.c, self.board = c, board
        self.looks = []  # what a person should look at

    def who(self, name):
        project, _, agent = self.c.line(str(name)).partition('/')
        color = int(hashlib.sha256(project.encode()).hexdigest()[:4], 16) % 360
        return tag('span', esc(project), tag('small', '/' + esc(agent)) if agent else '', class_='who', style='--hue:%d' % color)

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
                    self.looks.append((SWAYS, e.get('path') or folder + name + '.md' if not own or c.sways(b, own) else own))

    # -- work
    def task(self, name, w):
        c, b = self.c, self.board
        title, folded = self.title(w['subject'])
        if w['state'] == 'unreadable':
            why = 'It ' + c.described(b, w)
            self.looks.append(('No agent takes this work', '%s. %s' % (title, why)))
            return tag('article', tag('h4', esc(title)), self.text(folded), tag('p', esc(why)), class_='card odd')
        late, missing, marks = c.expired(w), c.missing(b, w) if w['state'] != 'done' else [], []
        if late:
            self.looks.append(('The time for this work ran out', title))
        if w['state'] == 'free':
            marks.append(tag('span', 'waits', class_='mark') if missing else tag('span', 'ready', class_='mark good') if w['goal'] else '')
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
        facts += [('Waits for', ', '.join(map(esc, missing)))] if missing else []
        facts += [('Who waits', ' '.join(map(self.who, w['waiting'])))] if w['waiting'] else []
        facts += [('Planned by', self.who(w['planned-by']))] if w['planned-by'] and w['planned-by'] != w['agent'] else []
        rows.append(tag('dl', *(tag('dt', k) + tag('dd', v) for k, v in facts)) if facts else '')
        return tag('article', *rows, class_='card' + (' late' if late else ''))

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
            out.append(tag('section', tag('h3', title, tag('small', str(len(names)))), *cards or [tag('p', 'Nothing', class_='none')],
                           tag('p', '%d older ones are on the board' % rest, class_='none') if rest else '', class_='column'))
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
        return tag('details', tag('summary', tag('strong', esc(title)), ' ', waits, tag('small', ' ', self.who(first['from']), ' ', when(
            self.c, talk[-1]['sent']))), *(self.message(m, None if folded else first['about']) for m in talk), class_='talk',
            open='' if owing and len(talk) < 4 else None)

    def talks(self):
        talks = sorted(self.board.talks.items(), key=lambda t: t[1][-1]['sent'], reverse=True)
        waiting = [t for t in talks if self.owing(t[1])]
        rest = [t for t in talks if not self.owing(t[1])]
        out = []
        for title, some, most in (('Open questions', waiting, len(waiting)), ('Other messages', rest, SHOWN)):
            out.append(tag('section', tag('h3', title, tag('small', str(len(some)))), *(self.talk(*t) for t in some[:most]) if some else [
                tag('p', 'None', class_='none')], tag('p', '%d older ones are on the board' % (len(some) - most), class_='none') if len(
                    some) > most else ''))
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
        return tag('section', tag('h3', 'Projects', tag('small', str(len(rows)))),
                   tag('ul', *rows, class_='projects') if rows else tag('p', 'None yet', class_='none'))

    def whole(self):
        c, b = self.c, self.board
        title = tag('h2', esc(c.folder_name(b.address)), tag('small', ' ', esc(c.shown(b.place))))
        if b.broken:
            return tag('main', title, tag('p', esc(b.broken), class_='look'))
        public = b.openness() == c.PUBLIC
        body = [self.columns(), self.talks(), self.projects()]  # the first of these fills self.looks
        self.looks += [('This file is not understood', path) for path in b.odd]
        self.steers()
        looks = [tag('li', why, ': ', tag('strong', esc(c.line(what)))) for why, what in dict.fromkeys(self.looks)]
        for_whom = 'Everybody can read this board.' if public else 'Only for: ' + esc(', '.join(b.only_for)) if b.only_for else (
            'Any project that can read its repository may use it.')
        for_whom += '' if public else esc(b.readers())
        return tag('main', title, tag('p', for_whom, class_='open' if public else 'closed'), tag('section', tag(
            'h3', 'Needs a look', tag('small', str(len(looks)))), tag('ul', *looks), class_='look') if looks else '', *body)


STYLE = '''
:root{color-scheme:light dark;--back:#f6f7f9;--card:#fff;--text:#1c2024;--soft:#5b6470;--line:#d9dee4;--good:#1a7f4b;--bad:#b3261e;--link:#1657c0}
@media(prefers-color-scheme:dark){:root{--back:#14171a;--card:#1e2327;--text:#e6e9ec;--soft:#9aa5b1;--line:#333b43;--good:#5bc98c;--bad:#ff8a80;--link:#8ab4ff}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:80rem;padding:1rem;background:var(--back);color:var(--text);font:1rem/1.5 system-ui,sans-serif;overflow-wrap:anywhere}
header{display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center}
h1{font-size:1.4rem;margin:0;flex:1 0 auto}
h2{font-size:1.2rem;margin:2rem 0 0}h2 small{font-weight:400}h3{font-size:1rem;margin:1.5rem 0 .5rem}h3 small{color:var(--soft);margin-left:.5rem}
h4{font-size:1rem;margin:0}p{margin:.25rem 0}small,time,dl,.none,.open,.closed{color:var(--soft);font-size:.875rem}
a{color:var(--link)}
input{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.4rem .75rem;width:20rem;max-width:100%}
@media(max-width:40rem){label,input{width:100%}}
time{white-space:nowrap}
.columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(18rem,100%),1fr));gap:1rem;align-items:start}
.card,.talk,.look{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.75rem;margin:0 0 .5rem}
.look{border-color:var(--bad)}.look h3{margin-top:0}.late,.odd{border-color:var(--bad)}
.marks{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center}
.mark{font-size:.8rem;border:1px solid currentColor;border-radius:1rem;padding:0 .5rem;color:var(--soft)}.good{color:var(--good)}.bad{color:var(--bad)}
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
for (const t of document.querySelectorAll('time')) {
  const d = new Date(t.dateTime);
  if (!isNaN(d)) { t.textContent = d.toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}); t.title = t.dateTime; }
}
const box = document.querySelector('input');
box.addEventListener('input', () => {
  const words = box.value.toLowerCase().split(/\\s+/).filter(Boolean);
  for (const e of document.querySelectorAll('.card,.talk,.projects>li')) {
    const text = e.textContent.toLowerCase();
    e.hidden = !words.every(w => text.includes(w));
  }
});
'''


def page(c, boards):
    """The whole page, as one text.  It may load nothing, and run only the script above."""
    script = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    rule = "default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-%s'" % script
    now = c.stamp(datetime.datetime.now(datetime.timezone.utc))
    return c.clean('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="%s">\n' \
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Agent boards</title>\n<style>%s</style>\n</head>\n' \
        '<body>\n%s\n%s\n<script>%s</script>\n</body>\n</html>\n' % (
            esc(rule), STYLE, tag('header', tag('h1', 'Agent boards'), tag('span', 'As of ', when(c, now)), tag('label', tag(
                'input', type='search', placeholder='Find', aria_label='Find').replace('</input>', ''))),
            '\n'.join(each(c, b) for b in boards), SCRIPT))


def each(c, board):
    """One board.  If something on it cannot be shown, the others still are."""
    try:
        return Page(c, board).whole()
    except Exception as e:  # what it can be is not known, because others write what is there
        board.broken = 'This board cannot be shown: %s: %s' % (type(e).__name__, e)
        return Page(c, board).whole()


def look(board):
    try:
        board.look()
    except Exception as e:
        board.broken = 'This board cannot be read: %s: %s' % (type(e).__name__, e)


def show(a):
    c = reader()
    try:
        here = c.Here()
        known, chosen = c.places(here, a.board)
        # In git's own folder of this checkout nobody commits it by mistake, and the next page takes its place.
        path = pathlib.Path(os.path.realpath(a.output)) if a.output else pathlib.Path(
            here.own or tempfile.mkdtemp(prefix='agent-board-'), 'agent-board.html')
        if a.output and path.exists() and not path.is_file():
            raise Stop('%s is not a file.' % path)
        with tempfile.TemporaryDirectory(prefix='agent-board-') as folder:
            boards = [c.Board(p, os.path.join(folder, str(n)), lambda board: c.Me('nobody', 'nobody'), here)
                      for n, p in enumerate(known) if chosen in (None, p)]
            with concurrent.futures.ThreadPoolExecutor(c.AT_ONCE) as pool:
                list(pool.map(look, boards))
            save(path, page(c, boards).encode('utf-8', 'replace'))
    except c.Failed as e:
        raise Stop(str(e))
    print(path)
    if not a.output:
        webbrowser.open(path.as_uri())
    return 1 if any(b.broken for b in boards) else 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--board', metavar='ADDRESS')
    ap.add_argument('--output', metavar='FILE')
    try:
        return show(ap.parse_args(argv))
    except (Stop, OSError, http.client.HTTPException) as e:
        print('Error: %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
