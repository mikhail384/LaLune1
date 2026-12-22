from pathlib import Path
import sys
which=sys.argv[1];t=Path(which,'Backend/Android/Backend.kt').read_text()
def extract(s,p):
 start=s.index(p);i=s.index('{',start);level=1;j=i+1
 while level: level+=(s[j]=='{')-(s[j]=='}');j+=1
 return s[start:j]
sse=t[t.index('    private inner class EventStream('):t.index('    private fun emit(')]
stop=extract(t,'    fun stop() {');emit=extract(t,'    private fun emit(')
assert 'thread(isDaemon = true) { handleClient(client) }' in t
assert 'handleSse(s, output); return' in t and 'handleLogsSse(s, output); return' in t
Path('lab-out').mkdir(exist_ok=True)
Path('lab-out/Harness.kt').write_text(Path('tests/header.kt.inc').read_text()+'\n'+stop+'\n'+sse+'\n'+emit+'\n}\n'+Path('tests/cases.kt.inc').read_text())
