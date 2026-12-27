#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""Real file/publication boundaries and interrupted first-handoff behavior."""
from pathlib import Path
import hashlib,json,os,sys,tempfile,unittest,importlib.machinery,importlib.util
REPO=Path(__file__).resolve().parents[2]
loader=importlib.machinery.SourceFileLoader('baseline',str(REPO/'image/luma-desktop/rootfs/usr/libexec/luma-app-baseline'))
spec=importlib.util.spec_from_loader(loader.name,loader);baseline=importlib.util.module_from_spec(spec);loader.exec_module(baseline)
input_loader=importlib.machinery.SourceFileLoader('baseline_input',str(REPO/'scripts/os/lib/app_baseline.py'))
input_spec=importlib.util.spec_from_loader(input_loader.name,input_loader);baseline_input=importlib.util.module_from_spec(input_spec);input_loader.exec_module(baseline_input)

class Ref:
    def __init__(self,commit):self.commit=commit
    def get_commit(self):return self.commit

class Handoff(unittest.TestCase):
    def setUp(self):
        # These root-owned boundaries must execute in the normal root builder,
        # rather than mocking ownership checks away on a user's /tmp directory.
        self.assertEqual(os.geteuid(),0)
        self.tmp=tempfile.TemporaryDirectory(prefix='handoff-',dir=sys.argv[1]);self.home=Path(self.tmp.name);self.root=self.home/'baseline';self.root.mkdir();self.state=self.home/'state'
        self.apps=json.loads((REPO/'config/os/first-party-app-baseline.json').read_text())['applications']
        (self.root/'shipping.json').write_bytes((REPO/'config/os/first-party-app-baseline.json').read_bytes())
        roles={'schema':'org.projectluma.first-party-app-roles/v1','roles':{a:'signed-system-flatpak' for a in self.apps}}
        self.write('roles.json',roles)
        # The test fixture uses the actual maintained public key, not a fake key
        # admitted by weakening the production issuer boundary.
        import base64,configparser
        config=configparser.ConfigParser();config.read(REPO/'config/os/flatpak/luma.flatpakrepo')
        (self.root/'luma-depot.gpg').write_bytes(base64.b64decode(config['Flatpak Repo']['GPGKey']))
        refs=[f'runtime/{n}/x86_64/44' for n in sorted(baseline.RUNTIMES)]+[f'app/{a}/x86_64/beta' for a in self.apps]
        self.rows=[]
        for ref in refs:
            body=ref.encode();h=hashlib.sha256(body).hexdigest();(self.root/(h+'.flatpak')).write_bytes(body)
            self.rows.append({'ref':ref,'commit':h,'sha256':h,'bytes':len(body),'file':h+'.flatpak'})
        self.manifest={'schema':'org.projectluma.offline-app-baseline/v1','architecture':'x86_64','selection_scope':'os-shipping','shipping_contract_sha256':baseline.digest(self.root/'shipping.json'),'role_contract_sha256':baseline.digest(self.root/'roles.json'),'public_key_sha256':baseline.digest(self.root/'luma-depot.gpg'),'bundles':self.rows}
        self.write('manifest.json',self.manifest);self.installed={};self.calls=[];self.inventories=0
    def tearDown(self):self.tmp.cleanup()
    def write(self,name,value):(self.root/name).write_text(json.dumps(value)+'\n')
    def inventory(self):self.inventories+=1;return self.installed
    def install(self,path,key,row):self.calls.append(row['ref']);self.installed[row['ref']]=Ref(row['commit']);return self.installed[row['ref']]
    def verify(self,ref,expected):self.assertIn(expected,self.installed)
    def run_handoff(self,install=None):
        one=install or self.install
        return baseline.handoff(self.root,self.state,'x86_64',self.inventory,self.verify,
                                lambda root,rows:{row['ref']:one(root/row['file'],root/'luma-depot.gpg',row) for row in rows})
    def test_retirement_runs_before_completed_baseline_shortcut_and_retries(self):
        from luma_installer import retired_apps
        from unittest import mock
        self.state.mkdir();(self.state/'installed-v1.json').write_text('{}')
        events=[]
        with mock.patch.object(baseline,'STATE',self.state),mock.patch.object(baseline.os,'geteuid',return_value=0), \
             mock.patch.object(baseline,'handoff',side_effect=lambda *_:events.append('handoff')), \
             mock.patch.object(retired_apps,'reconcile_current',side_effect=lambda **_:events.append('retire')):
            baseline.main();baseline.main()
        self.assertEqual(events,['retire','handoff','retire','handoff'])
        with mock.patch.object(baseline,'STATE',self.state),mock.patch.object(baseline.os,'geteuid',return_value=0), \
             mock.patch.object(baseline,'handoff') as handoff, \
             mock.patch.object(retired_apps,'reconcile_current',side_effect=RuntimeError('retry')):
            with self.assertRaises(RuntimeError):baseline.main()
            handoff.assert_not_called()

    def test_the_fallback_yields_once_the_login_screen_is_up(self):
        from luma_installer import retired_apps
        from luma_installer.app_baseline_progress import Progress,read
        from unittest import mock
        test,seen=self,[];status=self.home/'status.json';progress=Progress(status,wait=baseline.LOGIN_WAIT,notify=lambda _:None)
        class Flatpaks:
            def __init__(self,key,jobs,unpacked,prefix):self.jobs,self.unpacked,self.prefix=jobs,unpacked,prefix
            def installed(self):return {}
            def verify(self,ref,name):pass
            def install(self,root,rows):
                seen.append((self.jobs()>=1,self.prefix()));progress.release(background=False);seen.append((self.jobs(),self.prefix()))
                for row in rows:self.unpacked(row)
                doc=read(status);test.assertEqual((doc['apps_ready'],doc['apps_total']),(len(test.apps),len(test.apps)))
                return {row['ref']:Ref(row['commit']) for row in rows}
        with mock.patch.multiple(baseline,STATE=self.state,BASELINE=self.root,Flatpaks=Flatpaks,release_bundles=lambda:None), \
             mock.patch.object(baseline.platform,'machine',lambda:'x86_64'), \
             mock.patch.object(retired_apps,'reconcile_current',lambda **_:None):
            self.assertEqual(baseline.run(progress),'completed')
        self.assertEqual(seen,[(True,[]),(1,['ionice','-c3'])])
        self.assertLessEqual(baseline.LOGIN_WAIT,15)

    def test_changed_bundle_refused_before_any_install(self):
        (self.root/self.rows[0]['file']).write_bytes(b'changed')
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertEqual(self.calls,[])
    def test_linked_input_and_marker_refused(self):
        p=self.root/self.rows[0]['file'];p.unlink();p.symlink_to('/etc/passwd')
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertEqual(self.calls,[])
        p.unlink();p.write_bytes(self.rows[0]['ref'].encode());self.run_handoff();marker=self.state/'installed-v1.json';marker.unlink();marker.symlink_to('/etc/passwd')
        with self.assertRaises(ValueError):self.run_handoff()
    def test_newer_existing_app_preserved_and_later_removal_not_reseeded(self):
        app=next(r for r in self.rows if r['ref'].startswith('app/'));self.installed[app['ref']]=Ref('e'*64)
        self.assertEqual(self.run_handoff(),'completed');self.assertNotIn(app['ref'],self.calls)
        self.assertEqual(self.installed[app['ref']].get_commit(),'e'*64)
        self.installed.pop(app['ref']);self.calls.clear();self.assertEqual(self.run_handoff(),'already-handed-off');self.assertEqual(self.calls,[])
    def test_interruption_preserves_successful_transactions_and_resumes_only_missing(self):
        def fail(path,key,row):
            if len(self.calls)==2:raise RuntimeError('interrupted transaction')
            return self.install(path,key,row)
        with self.assertRaises(RuntimeError):self.run_handoff(fail)
        self.assertFalse((self.state/'installed-v1.json').exists());first=set(self.calls);self.calls.clear();self.run_handoff();self.assertFalse(first&set(self.calls))

    def test_installed_refs_are_inventoried_once(self):
        self.assertEqual(self.run_handoff(),'completed')
        self.assertEqual(self.inventories,1)

    def test_install_must_return_the_exact_deployed_commit(self):
        with self.assertRaisesRegex(ValueError,'did not deploy'):
            self.run_handoff(lambda path,key,row:Ref('f'*64))
        self.assertFalse((self.state/'installed-v1.json').exists())
    def test_foreign_existing_signature_refusal_never_replaces_it(self):
        row=self.rows[0];self.installed[row['ref']]=Ref(row['commit'])
        self.verify=lambda *args:(_ for _ in ()).throw(ValueError('foreign signature'))
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertEqual(self.calls,[]);self.assertFalse((self.state/'installed-v1.json').exists())
    def test_optional_or_incomplete_ref_closure_refused(self):
        self.manifest['bundles']=self.rows[:-1];self.write('manifest.json',self.manifest)
        with self.assertRaises(ValueError):self.run_handoff()
        self.manifest['bundles']=self.rows;self.write('manifest.json',self.manifest)
        shipping=json.loads((self.root/'shipping.json').read_text());shipping['applications'][0]='org.projectluma.Write';self.write('shipping.json',shipping)
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertEqual(self.calls,[])
    def test_gtk3_theme_runtimes_install_together_or_not_at_all(self):
        themes=[]
        for name in sorted(baseline.THEMES):
            ref=f'runtime/{name}/x86_64/3.22';body=ref.encode();h=hashlib.sha256(body).hexdigest()
            (self.root/(h+'.flatpak')).write_bytes(body)
            themes.append({'ref':ref,'commit':h,'sha256':h,'bytes':len(body),'file':h+'.flatpak'})
        self.manifest['bundles']=self.rows+themes[:1];self.write('manifest.json',self.manifest)
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertEqual(self.calls,[])
        self.manifest['bundles']=self.rows+themes;self.write('manifest.json',self.manifest)
        self.assertEqual(self.run_handoff(),'completed')
        self.assertTrue({row['ref'] for row in themes}<=set(self.calls))
    def test_linked_state_ancestor_refused(self):
        target=self.home/'other';target.mkdir();link=self.home/'linked';link.symlink_to(target,target_is_directory=True);self.state=link/'state'
        with self.assertRaises(ValueError):self.run_handoff()
        self.assertFalse((target/'state').exists())
    def test_marker_publication_is_exclusive_and_keeps_original(self):
        self.run_handoff();marker=self.state/'installed-v1.json';original=marker.read_bytes()
        with self.assertRaises(ValueError):baseline.finish(self.state,'a'*64,{})
        self.assertEqual(marker.read_bytes(),original)
    def test_os_input_admits_exact_files_and_records_bundle_identity(self):
        admitted=baseline_input.admit(self.root,REPO/'config/os/first-party-app-baseline.json')
        self.assertEqual(admitted['applications'],len(self.apps));self.assertEqual(admitted['runtimes'],3)
        self.assertEqual(admitted['bundles'],self.rows)
        self.assertEqual(admitted['bundle_bytes'],sum(r['bytes'] for r in self.rows))
        self.assertEqual(admitted['manifest_sha256'],baseline.digest(self.root/'manifest.json'))
    def test_cross_host_arm_input_requires_arm_target(self):
        for row in self.rows:
            (self.root/row['file']).unlink()
            row['ref']=row['ref'].replace('/x86_64/','/aarch64/')
            body=row['ref'].encode();h=hashlib.sha256(body).hexdigest()
            row.update(commit=h,sha256=h,bytes=len(body),file=h+'.flatpak')
            (self.root/row['file']).write_bytes(body)
        self.manifest['architecture']='aarch64'
        self.write('manifest.json',self.manifest)
        result=baseline_input.admit(self.root,REPO/'config/os/first-party-app-baseline.json','aarch64')
        self.assertEqual(result['architecture'],'aarch64')
        with self.assertRaises(ValueError):
            baseline_input.admit(self.root,REPO/'config/os/first-party-app-baseline.json','x86_64')

    def test_os_input_refuses_a_different_source_selection(self):
        other=self.home/'other-shipping.json';other.write_text('{"schema":"different"}')
        with self.assertRaises(ValueError):baseline_input.admit(self.root,other)
    def test_os_input_refuses_corrupt_bundle_before_composition(self):
        (self.root/self.rows[-1]['file']).write_bytes(b'corrupt input')
        with self.assertRaises(ValueError):baseline_input.admit(self.root,REPO/'config/os/first-party-app-baseline.json')
    def test_os_input_refuses_unexpected_extra_input(self):
        (self.root/'unexpected').write_text('not part of the baseline')
        with self.assertRaises(ValueError):baseline_input.admit(self.root,REPO/'config/os/first-party-app-baseline.json')

class Together(unittest.TestCase):
    """Several imports at a time, none after a failure, none left behind."""
    def setUp(self):self.running=set();self.most=0;self.started=[];self.fail=set()
    def popen(self,command):
        name=command[0];self.started.append(name);self.running.add(name);self.most=max(self.most,len(self.running));test=self
        class Process:
            left=len(test.started)%3+1
            def poll(self):
                self.left-=1
                if self.left>0:return None
                test.running.discard(name);return int(name in test.fail)
        return Process()
    def run_all(self,jobs,count=9):
        done=[];baseline.run_together([(str(n),[str(n)]) for n in range(count)],jobs,done.append,popen=self.popen,sleep=lambda _:None);return done
    def test_at_most_so_many_and_every_one(self):
        self.assertEqual(sorted(self.run_all(lambda:4)),sorted(map(str,range(9))));self.assertEqual(self.most,4)
        self.setUp();self.run_all(lambda:0);self.assertEqual(self.most,1)
        self.assertEqual(self.run_all(lambda:4,0),[])
    def test_fewer_once_the_login_screen_is_up(self):
        import itertools
        turns=itertools.count();self.run_all(lambda:4 if next(turns)<3 else 1);self.assertLessEqual(self.most,4)
        self.assertEqual(len(self.started),9)
    def test_a_failure_waits_for_the_rest_and_starts_no_more(self):
        import subprocess
        self.fail={'1'}
        with self.assertRaises(subprocess.CalledProcessError):self.run_all(lambda:3)
        self.assertEqual(self.running,set());self.assertLess(len(self.started),9)

@unittest.skipUnless(__import__('shutil').which('flatpak') and __import__('shutil').which('gpg'),'needs flatpak and gpg')
class RealFlatpaks(unittest.TestCase):
    """Flatpaks with the real flatpak: a runtime and two applications signed by
    a key of this test, into an empty system installation without a network."""
    def test_one_transaction_each_for_runtimes_and_applications(self):
        import subprocess,shutil
        tmp=Path(tempfile.mkdtemp(prefix='real-flatpaks-',dir=sys.argv[1]));self.addCleanup(shutil.rmtree,tmp,ignore_errors=True)
        keys=Path(tempfile.mkdtemp(prefix='lk-',dir='/run'));self.addCleanup(shutil.rmtree,keys,ignore_errors=True)
        def run(*args):
            result=subprocess.run(list(map(str,args)),capture_output=True,text=True);self.assertEqual(result.returncode,0,(args,result.stderr));return result.stdout
        run('gpg','--homedir',keys,'--batch','--passphrase','','--quick-gen-key','Test apps','rsa2048','sign','1d')
        finger=next(l.split(':')[9] for l in run('gpg','--homedir',keys,'--with-colons','--list-keys').splitlines() if l.startswith('fpr:'))
        (tmp/'key.gpg').write_bytes(subprocess.run(['gpg','--homedir',str(keys),'--export'],check=True,capture_output=True).stdout)
        arch=os.uname().machine;repo=tmp/'repo';rows=[];folder=tmp/'bundles';folder.mkdir()
        for name in ('org.test.Platform','org.test.One','org.test.Two'):
            tree=tmp/name;runtime=name.endswith('Platform');kind,branch=('runtime','44') if runtime else ('app','beta')
            for sub in ('usr','files'):(tree/sub).mkdir(parents=True)
            (tree/('usr' if runtime else 'files')/'data').write_text(name*50)
            if not runtime:(tree/'export/share/applications').mkdir(parents=True);(tree/f'export/share/applications/{name}.desktop').write_text('[Desktop Entry]\nType=Application\nName=x\nExec=x\n')
            head='[Runtime]' if runtime else '[Application]'
            (tree/'metadata').write_text(f'{head}\nname={name}\nruntime=org.test.Platform/{arch}/44\nsdk=org.test.Platform/{arch}/44\n'+('' if runtime else 'command=x\n'))
            run('flatpak','build-export','--disable-sandbox',f'--gpg-sign={finger}',f'--gpg-homedir={keys}',*(['--runtime'] if runtime else []),repo,tree,branch)
            run('flatpak','build-bundle',*(['--runtime'] if runtime else []),repo,folder/name,name,branch)
            ref=f'{kind}/{name}/{arch}/{branch}'
            rows.append({'ref':ref,'commit':run('ostree',f'--repo={repo}','rev-parse',ref).strip(),'file':name,'bytes':(folder/name).stat().st_size})
        (tmp/'system').mkdir()
        # In a process of its own: libflatpak reads FLATPAK_SYSTEM_DIR once.
        script='''
import importlib.machinery,importlib.util,json,os,sys
from pathlib import Path
os.unshare(os.CLONE_NEWNET)
from luma_installer import native_app_roles
loader=importlib.machinery.SourceFileLoader('b',sys.argv[1]);b=importlib.util.module_from_spec(importlib.util.spec_from_loader('b',loader));loader.exec_module(b)
native_app_roles.SIGNING_FINGERPRINTS=frozenset(sys.argv[4:])
folder,rows,seen,ran=Path(sys.argv[2]),json.loads(sys.argv[3]),[],[]
real=b.subprocess.run
b.subprocess.run=lambda command,*a,**k:(ran.append(command[1:3]),real(command,*a,**k))[1]
f=b.Flatpaks(folder.parent/'key.gpg',lambda:2,lambda row:seen.append(row['ref']))
found=f.install(folder,rows)
for row in rows:assert found[row['ref']].get_commit()==row['commit'];f.verify(found[row['ref']],row['ref'])
assert sorted(seen)==sorted(row['ref'] for row in rows),seen
assert ran.count(['install','--system'])==2,ran
assert all(f.imported(row) for row in rows)
native_app_roles.SIGNING_FINGERPRINTS=frozenset({'0'*40})
try:f.install(folder,rows)
except native_app_roles.RoleProblem:print('refused')
'''
        home=tmp/'home';home.mkdir()
        env=dict(os.environ,FLATPAK_SYSTEM_DIR=str(tmp/'system'),HOME=str(home),PYTHONPATH=str(REPO/'src/luma-installer'))
        result=subprocess.run([sys.executable,'-c',script,str(REPO/'image/luma-desktop/rootfs/usr/libexec/luma-app-baseline'),str(folder),json.dumps(rows),finger],env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr);self.assertIn('refused',result.stdout)
        self.assertTrue((tmp/'system/exports/share/applications/org.test.One.desktop').exists())

class RemoteTrust(unittest.TestCase):
    """A reset during the first handoff leaves the remote without its keyring."""
    def setUp(self):
        import shutil
        if os.geteuid()!=0 or not shutil.which('flatpak') or not shutil.which('ostree'):self.skipTest('needs root, flatpak and ostree')
        self.tmp=tempfile.TemporaryDirectory(prefix='remote-trust-',dir=sys.argv[1]);self.addCleanup(self.tmp.cleanup)
        home=Path(self.tmp.name);self.repo=home/'repo'
        import subprocess,base64,configparser
        subprocess.run(['ostree','init','--mode=bare-user-only','--repo='+str(self.repo)],check=True)
        # The state found after the reset: remotes.d applied, keyring lost.
        with (self.repo/'config').open('a') as config:
            config.write('[remote "luma"]\nurl=https://dl.simplyluma.com/repo/\ngpg-verify=true\ngpg-verify-summary=true\n')
        config=configparser.ConfigParser();config.read(REPO/'config/os/flatpak/luma.flatpakrepo')
        self.key=home/'luma-depot.gpg';self.key.write_bytes(base64.b64decode(config['Flatpak Repo']['GPGKey']))
        self.env=dict(os.environ,FLATPAK_SYSTEM_DIR=str(home))
    def run_flatpak(self,argv,check):
        import subprocess
        return subprocess.run(argv,check=check,env=self.env)
    def keys(self):
        import subprocess
        out=subprocess.run(['ostree','--repo='+str(self.repo),'remote','gpg-list-keys','luma'],capture_output=True,text=True).stdout
        return out.replace(' ','')
    def test_existing_remote_without_keyring_gets_the_pinned_key(self):
        fingerprint='069E001599679B49042FE40885FCC398C02A8BEE'
        self.assertNotIn(fingerprint,self.keys())
        baseline.trust_remote(self.key,self.run_flatpak)
        self.assertIn(fingerprint,self.keys())
        baseline.trust_remote(self.key,self.run_flatpak)
        self.assertIn(fingerprint,self.keys())

if __name__=='__main__':
    parent=sys.argv[1];unittest.main(argv=[sys.argv[0]])
