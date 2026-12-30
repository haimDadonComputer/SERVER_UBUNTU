import json, os, pathlib, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]/'helper'))
import project_runner as runner
import dependency_cache as cache


class DependencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.config = {'state_dir':str(self.root/'state'), 'kind':'node','mode':'npm',
                       'script':'start','testScript':'test','buildScript':'build'}
        self.calls = []
        self.enterContext(patch.object(cache,'toolchain',return_value=['node24','npm11']))
        self.enterContext(patch.object(runner,'BUILD_CONFIG',self.config))
        self.enterContext(patch.object(runner,'DEPENDENCY_CACHE',{}))
        self.enterContext(patch.object(runner,'command',side_effect=self.command))

    def target(self, index):
        target = self.root/(str(index)+'-aaaaaaaaaa')
        target.mkdir()
        (target/'package.json').write_text(json.dumps({'scripts':{'test':'test','build':'build'}}))
        (target/'package-lock.json').write_text('{"packages":{"":{}}}')
        (target/'index.js').write_text(str(index))
        return target

    def command(self, target, argv, timeout, **kwargs):
        self.calls.append(argv[-1])
        if argv[2]=='ci':
            for folder in [cache.MODULES,cache.BROWSERS]:
                (target/folder).mkdir(parents=True)
                (target/folder/'binary').write_bytes(b'original')

    def warm(self):
        source = self.target(1)
        report = runner.build_target(self.root,source)
        self.assertEqual(self.calls,['ci','test','build'])
        runner.DEPENDENCY_CACHE = report['dependencyCache']
        self.calls.clear()
        return source

    def test_code_change_reuses_separate_modules_and_chrome_and_runs_tests_build(self):
        source = self.warm()
        target = self.target(2)
        report = runner.build_target(self.root,target)
        self.assertEqual(self.calls,['test','build'])
        self.assertEqual(report['dependencies'],'cached')
        self.assertTrue(report['chromeReused'])
        for key in ['dependenciesMs','testsMs','buildMs']:
            self.assertGreaterEqual(report[key],0)
        for folder in [cache.MODULES,cache.BROWSERS]:
            (target/folder/'binary').write_bytes(b'changed')
            self.assertEqual((source/folder/'binary').read_bytes(),b'original')

    def test_install_inputs_invalidate_cache(self):
        self.warm()
        for index,name in enumerate(['.npmrc','package.json','package-lock.json','.puppeteerrc.cjs'],2):
            target = self.target(index)
            with (target/name).open('a') as f:f.write(' ')
            self.assertEqual(runner.build_target(self.root,target)['dependencies'],'installed')
        with patch.object(runner,'BUILD_ENV',{'PUBLIC_API':'changed'}):
            self.assertEqual(runner.build_target(self.root,self.target(8))['dependencies'],'installed')
        with patch.object(cache,'toolchain',return_value=['new']):
            self.assertEqual(runner.build_target(self.root,self.target(9))['dependencies'],'installed')
        self.assertEqual(self.calls.count('ci'),6)

    def test_corruption_missing_browser_and_install_hooks_require_install(self):
        source = self.warm()
        (source/cache.BROWSERS/'binary').unlink()
        target = self.target(2)
        self.assertNotEqual(runner.build_target(self.root,target)['dependencies'],'cached')
        self.assertEqual((target/cache.BROWSERS/'binary').read_bytes(),b'original')
        (source/cache.BROWSERS/'binary').write_bytes(b'original')
        (source/cache.MODULES/'binary').write_bytes(b'corrupt')
        self.assertNotEqual(runner.build_target(self.root,self.target(3))['dependencies'],'cached')
        target = self.target(4)
        (target/'package.json').write_text('{"scripts":{"postinstall":"init","build":"build","test":"test"}}')
        self.assertNotIn('dependencyCache',runner.build_target(self.root,target))
        self.assertEqual(self.calls.count('ci'),3)

    @unittest.skipUnless(os.name=='posix','POSIX links')
    def test_links_remain_internal(self):
        target = self.target(1)
        modules = target/cache.MODULES
        modules.mkdir()
        (modules/'binary').write_bytes(b'ok')
        (modules/'link').symlink_to('binary')
        self.assertTrue(cache.fingerprint(target,False))
        (modules/'outside').symlink_to('../package.json')
        with self.assertRaises(ValueError):cache.fingerprint(target,False)
