"""Build and verify a release candidate bundle without publishing or installing."""
import contextlib,hashlib,http.client,io,json,os,shutil,subprocess,sys,tarfile,tempfile,threading,zipfile
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
def main():
    if os.geteuid()==0 or not __debug__:raise SystemExit('Nonroot test with checks enabled required')
    source=ROOT/'Core/Panel';web=source/'build/web';wrappers=ROOT/'Frontend/updater'
    files={f'build/web/{p.relative_to(web)}':p for p in web.rglob('*') if p.is_file()}
    files.update({p.name:p for p in source.glob('install-*.sh')})
    for name in ('panel.py','host_info.py','lalune-panel-host','requirements.txt'):files['server/'+name]=source/'server'/name
    for name in ('rovs-server.sh','tots-server.sh','mrtt-server.sh'):files['cores/'+name]=wrappers/name
    with tempfile.TemporaryDirectory(prefix='panel-layout-') as name:
        tmp=Path(name);archive=tmp/'qa.tar.gz';stage=tmp/'stage';stage.mkdir(mode=0o700)
        with tarfile.open(archive,'w:gz') as tar:
            for dest,path in sorted(files.items()):
                if not path.is_file() or path.is_symlink():raise RuntimeError('invalid fixture source: '+dest)
                info=tar.gettarinfo(str(path),arcname='LaLune-Panel/'+dest)
                with path.open('rb') as f:tar.addfile(info,f)
        with tarfile.open(archive) as tar:
            for x in tar.getmembers():
                dest=Path(x.name);assert x.isfile() and dest.parts[0]=='LaLune-Panel' and not dest.is_absolute() and '..' not in dest.parts
                out=stage/dest;out.parent.mkdir(parents=True,exist_ok=True);data=tar.extractfile(x).read();out.write_bytes(data)
                assert hashlib.sha256(files[str(dest.relative_to('LaLune-Panel'))].read_bytes()).digest()==hashlib.sha256(data).digest()
        pkg=stage/'LaLune-Panel'
        # This is the documented verification-only switch; no wrappers are executed.
        result=subprocess.run(['bash',str(pkg/'install-host.sh'),'--verify-core-bundle'],cwd=tmp,capture_output=True,check=True)
        assert result.stdout.decode().count(': OK')==3
        sys.path.insert(0,str(pkg/'server'));import panel,host_info
        assert Path(panel.__file__).resolve().is_relative_to(pkg.resolve())
        with patch.object(host_info.HostInfo,'action',side_effect=AssertionError('forbidden helper')) as h:
            with panel.create_server(('127.0.0.1',0),tmp/'fixture.sqlite',pkg/'build/web','only-qa') as server:
                thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02});thread.start()
                try:
                    for rel,kind in [('/', 'text/html'),('/main.dart.js','text/javascript'),('/flutter_bootstrap.js','text/javascript'),('/manifest.webmanifest','application/manifest+json')]:
                        with contextlib.closing(http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=4)) as c:
                            c.request('GET',rel);r=c.getresponse();data=r.read()
                            assert r.status==200 and kind in r.getheader('Content-Type')
                            assert data==(pkg/'build/web'/('index.html' if rel=='/' else rel[1:])).read_bytes()
                    with contextlib.closing(http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=2)) as c:
                        c.request('GET','/api/subscriptions');r=c.getresponse();assert r.status==401;r.read()
                finally:server.shutdown();thread.join(2)
                assert not thread.is_alive()
            h.assert_not_called()
        print('PASS: assembled test-only release layout (%d regular files), unpacked and rechecked bytes, verified 3 pinned wrappers without executing them, served 4 real archived web resources byte-for-byte, admin route protected.'%len(files))
        out=ROOT/'panel-candidate';out.mkdir(exist_ok=True)
        final=out/'LaLune-Panel-1.1.31.tar.gz'
        shutil.copyfile(archive,final)
        (out/'SHA256SUMS').write_text(hashlib.sha256(final.read_bytes()).hexdigest()+'  '+final.name+'\n')
    assert not tmp.exists();print('PASS: candidate archived; working database and temporary files removed.')
if __name__=='__main__':main()
