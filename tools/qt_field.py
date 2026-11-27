#!/usr/bin/python
"""Disposable real Wayland Qt widgets. No hooks into the production utility."""
import argparse
import json
import os
import sys
from PyQt6.QtCore import QEvent, QPoint, QSocketNotifier, QTimer, Qt
from PyQt6.QtGui import QFont, QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QTextEdit, QVBoxLayout, QWidget

p = argparse.ArgumentParser()
p.add_argument('--auto', action='store_true')
p.add_argument('--control', action='store_true', help='Read JSON commands on stdin; JSON acks on stdout')
args = p.parse_args()
app = QApplication(sys.argv[:1])
app.setApplicationName('typeglow-qt-test')
app.setDesktopFileName('typeglow-qt-test')
w = QWidget()
w.setWindowTitle('Typeglow — disposable Qt test')
w.resize(720, 440)
layout = QVBoxLayout(w)
layout.addWidget(QLabel('Typeglow: real Qt / Wayland fields. Nothing is saved.'))
line = QLineEdit()
line.setAccessibleName('Typeglow single line')
line.setFont(QFont('DejaVu Sans', 24))
layout.addWidget(line)
multi = QTextEdit()
multi.setAccessibleName('Typeglow multiline')
multi.setFont(QFont('DejaVu Sans', 24))
layout.addWidget(multi)
plain = QPlainTextEdit()
plain.setAccessibleName('Typeglow plain multiline negative control')
plain.setFont(QFont('DejaVu Sans', 24))
layout.addWidget(plain)
secret = QLineEdit()
secret.setAccessibleName('Typeglow password')
secret.setEchoMode(QLineEdit.EchoMode.Password)
layout.addWidget(secret)
w.show()
line.setFocus()
fields = dict(line=line, multi=multi, plain=plain, password=secret)

def snapshot():
    f = app.focusWidget()
    field = next((name for name, widget in fields.items() if widget is f), None)
    if f is None or field is None:
        return dict(field=None, focused=False)
    pos = f.mapTo(w, QPoint(0, 0))
    caret = f.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle)
    # QTextEdit's input-method rectangle is relative to the edit widget itself.
    # cursorRect() is instead viewport-local, so report both independently.
    out = dict(field=field, focused=f.hasFocus(), widget=[pos.x(), pos.y(), f.width(), f.height()],
               caret=[pos.x() + caret.x(), pos.y() + caret.y(), caret.width(), caret.height()],
               window_size=[w.width(), w.height()], dpr=w.devicePixelRatioF())
    if f is not secret:
        if isinstance(f, QLineEdit):
            out.update(count=len(f.text()), cursor=f.cursorPosition())
        else:
            c = f.textCursor()
            r = f.cursorRect(c)
            vp = f.viewport().mapTo(w, QPoint(0, 0))
            out.update(count=f.document().characterCount()-1, cursor=c.position(),
                       viewport=[vp.x(), vp.y(), f.viewport().width(), f.viewport().height()],
                       cursor_rect=[vp.x()+r.x(), vp.y()+r.y(), r.width(), r.height()],
                       scroll=f.verticalScrollBar().value())
    return out

def info(stage):
    print(json.dumps(dict(stage=stage, **snapshot())), flush=True)

pending = []
busy = False
buffer = b''

def execute_next():
    global busy
    if busy or not pending:
        return
    busy = True
    request = pending.pop(0)
    op = request.get('op')
    try:
        f = app.focusWidget()
        if op == 'focus':
            fields[request['field']].setFocus()
        elif op == 'type':
            if f not in fields.values():
                raise ValueError('no active test field')
            for ch in request['text']:
                if ch == '\n':
                    QTest.keyClick(f, Qt.Key.Key_Return)
                elif ord(ch) < 128:
                    QTest.keyClicks(f, ch, delay=1)
                elif isinstance(f, QLineEdit):
                    f.insert(ch)
                else:
                    f.insertPlainText(ch)
        elif op == 'key':
            key = getattr(Qt.Key, 'Key_' + request['key'])
            modifiers = Qt.KeyboardModifier.NoModifier
            for name in request.get('modifiers', []):
                modifiers |= getattr(Qt.KeyboardModifier, name + 'Modifier')
            QTest.keyClick(f, key, modifiers)
        elif op == 'cursor':
            offset = int(request['offset'])
            if isinstance(f, QLineEdit):
                f.setCursorPosition(offset)
            else:
                c = f.textCursor()
                c.setPosition(offset)
                f.setTextCursor(c)
        elif op == 'set':
            if isinstance(f, QLineEdit):
                f.setText(request['text'])
            else:
                f.setPlainText(request['text'])
        elif op == 'scroll':
            f.verticalScrollBar().setValue(int(request['value']))
        elif op not in ('info', 'quit'):
            raise ValueError('unknown operation')
        error = None
    except Exception as ex:
        error = type(ex).__name__

    def acknowledge():
        global busy
        print(json.dumps(dict(id=request.get('id'), op=op, ok=error is None,
                              error=error, **snapshot())), flush=True)
        busy = False
        if op == 'quit':
            app.quit()
        else:
            QTimer.singleShot(0, execute_next)
    # Let the real Qt layout and accessibility bridge process the operation first.
    QTimer.singleShot(35, acknowledge)

def read_commands():
    global buffer
    data = os.read(sys.stdin.fileno(), 65536)
    if not data:
        notifier.setEnabled(False)
        app.quit()
        return
    buffer += data
    while b'\n' in buffer:
        line_data, buffer = buffer.split(b'\n', 1)
        try:
            request = json.loads(line_data)
            if not isinstance(request, dict):
                raise ValueError()
            pending.append(request)
        except Exception:
            print(json.dumps(dict(ok=False, error='invalid command')), flush=True)
    execute_next()

if args.control:
    notifier = QSocketNotifier(sys.stdin.fileno(), QSocketNotifier.Type.Read)
    notifier.activated.connect(read_commands)

def sequence():
    # Send genuine Qt key events; Unicode uses insert(), since QTest.keyClicks is ASCII only.
    info('line-ascii')
    QTest.keyClicks(line, 'abcdef', delay=65)
    QTimer.singleShot(1100, cyrillic)

def cyrillic():
    info('line-cyrillic')
    line.insert('Привіт')
    QTimer.singleShot(1100, middle)

def middle():
    info('middle-backspace')
    line.setCursorPosition(3)
    QTest.keyClicks(line, 'XY', delay=80)
    QTest.keyClick(line, Qt.Key.Key_Backspace)
    QTimer.singleShot(1100, multiline)

def multiline():
    multi.setFocus()
    info('newline')
    QTest.keyClicks(multi, 'one', delay=65)
    QTest.keyClick(multi, Qt.Key.Key_Return)
    QTest.keyClicks(multi, 'two', delay=65)
    QTimer.singleShot(1100, password)

def password():
    secret.setFocus()
    info('password')
    QTest.keyClicks(secret, 'test-secret', delay=50)
    QTimer.singleShot(1500, app.quit)

if args.auto:
    QTimer.singleShot(3000, sequence)
sys.exit(app.exec())
