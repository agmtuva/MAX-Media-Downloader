from pathlib import Path
p,=[p for p in Path('.venv/Lib/site-packages/pymax').rglob('inline.py') if 'class CallbackButton(' in p.read_text('utf8')]
s=p.read_text('utf8')
if '    intent: str\n' in s:
    assert s.count('    intent: str\n')==1
    p.write_text(s.replace('    intent: str\n','    intent: str = "default"\n'),'utf8')
assert 'intent: str = "default"' in p.read_text('utf8')