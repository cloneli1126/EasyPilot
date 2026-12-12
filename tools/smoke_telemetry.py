import sys, types, os

mod = types.ModuleType('openpilot.system.hardware')
mod.HARDWARE = None
sys.modules['openpilot'] = types.ModuleType('openpilot')
sys.modules['openpilot.system'] = types.ModuleType('openpilot.system')
sys.modules['openpilot.system.hardware'] = mod

TREE = sys.argv[1]
sys.path.insert(0, os.path.join(TREE, 'selfdrive', 'controls', 'lib'))
import epl_telemetry as T  # noqa: E402

print('import-ok', T.default_root())


class P:
    def get_bool(self, k):
        return {'EplLogEnabled': True}.get(k, False)

    def get(self, k):
        return {'DongleId': 'dev', 'CurrentRoute': 'r|1'}.get(k)

    def put_bool(self, k, v):
        pass

    def remove(self, k):
        pass


root = '/tmp/epl-smoke'
os.system('rm -rf ' + root)
t = T.EplTelemetry(P(), None, root=root, start_thread=False)
t.tick({'v': 1, 'lat': 1, 'allowed': 0}, now=0.0)
t.tick({'v': 1, 'lat': 1, 'allowed': 0}, now=2.0)   # 同一 now 域，才会判出"持续 1 s"
sealed = t.recorder.close()
print('sealed:', os.path.basename(sealed))
print(open(sealed, encoding='utf-8').read())
print('pending:', T.pending_summary(root))