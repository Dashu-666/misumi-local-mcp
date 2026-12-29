"""Local, read-only model source and verification service. No vendor connection."""
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import threading
import time
from decimal import Decimal
from typing import Protocol

from step_meta import read_step, InvalidStep

APP = Path(__file__).absolute().parent
UUID = 'dc48b8b4-823d-49b2-84ba-2a6db8dc2fac'
TARGET = 'MCSLC32-9.53-9.53'
LIMIT = Decimal('0.001')
MODEL_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}')
TOOLS = {
    'find_model': ('model_number', '精确定位本地型号及核查指纹，单独定位不代表几何已核验。'),
    'inspect_model': ('model_id', '以完整型号读取 STEP AP214、毫米单位、总成及实体。'),
    'verify_geometry': ('model_id', '根据完整型号重新读取文件并核对实体、标准孔与四项名义尺寸。'),
    'get_verified_model': ('model_number', '按完整型号查询并全面核验本地米思米联轴器 STEP，返回路径、型号、格式、实体、尺寸和中文结论。'),
}


class Stop(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


def require(ok, status, message):
    if not ok:
        raise Stop(status, message)


def safe_path(candidate, base, allow_missing=False):
    # Do not dereference junctions or symlinks, including parent components.
    p = Path(candidate)
    check = (p.is_absolute() and not p.drive.startswith('\\') and '..' not in p.parts
             and p.is_relative_to(base) and not any(':' in s or s.endswith((' ','.'))
                                                  for s in p.parts[1:]))
    require(check,'PATH_DENIED','路径超出允许范围')
    for item in [*reversed(p.parents), p]:
        try:
            info = item.lstat()
        except FileNotFoundError:
            if allow_missing:
                return p
            raise
        require(not (getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                and not stat.S_ISLNK(info.st_mode),'PATH_DENIED','不接受链接或重解析点')
        if item == p and not stat.S_ISDIR(info.st_mode):
            require(stat.S_ISREG(info.st_mode) and info.st_nlink==1,'PATH_DENIED','文件类型或链接数不符')
    return p


def project_root():
    for parent in APP.parents:
        info = parent/'00-AI管理'/'project.json'
        if info.is_file():
            safe_path(info, parent)
            require(json.loads(info.read_text('utf-8-sig'))['uuid']==UUID,'SYSTEM_ERROR','项目身份不符')
            return parent
    raise Stop('SYSTEM_ERROR','无有效的项目根目录')


def strict_object(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError('duplicate key')
    return obj


class ModelProvider(Protocol):
    """Future authorized sources must produce a local artifact for the same checks."""
    def search(self, number: str) -> dict: ...
    def get_parameters(self, item: dict) -> dict: ...
    def get_model(self, item: dict) -> Path: ...
    def get_source_info(self) -> str: ...


class LocalProvider:
    def __init__(self, root, task):
        self.task = task
        self.original = root / '单件验证_AP214'
        self.folder = Path(os.getenv('MISUMI_MODEL_DIR',self.original))
        self.index = Path(os.getenv('MISUMI_INDEX',APP / 'index.json'))

    def get_source_info(self):
        return 'local_step' if self.folder==self.original else 'isolated_local'

    def search(self, number):
        index = safe_path(self.index,self.task)
        require(index.suffix.lower()=='.json' and index.stat().st_size<=1024*1024,
                'SYSTEM_ERROR','索引格式或大小不符合要求')
        rows = json.loads(index.read_text('utf-8-sig'),object_pairs_hook=strict_object)['models']
        require(isinstance(rows,list),'SYSTEM_ERROR','索引结构错误')
        matches = [r for r in rows if r['model_number']==number]
        require(matches,'NOT_FOUND','本地模型库没有这个完整型号')
        require(len(matches)==1,'AMBIGUOUS','同型号登记了多个候选，未自动选择')
        return matches[0]

    def get_model(self, item):
        filename = item.get('file')
        require(isinstance(filename,str) and re.fullmatch(
            r'[a-zA-Z0-9_.-]+\.(?:stp|step)', filename, re.I) and not filename.startswith('.'),
            'PATH_DENIED','只接受库内单层 STEP 文件名')
        base = self.original if self.folder==self.original else self.task
        if base == self.original:
            require(filename==TARGET+'.stp','PATH_DENIED','原件目录仅允许核查指定型号')
        try:
            folder = safe_path(self.folder,base)
            path = safe_path(folder/filename,base)
            require(path.is_file(),'NOT_FOUND','登记的模型路径非文件')
            for other in folder.iterdir():
                if other != path and other.suffix.lower() in ('.step','.stp') and other.stem.lower()==item['model_number'].lower():
                    raise Stop('AMBIGUOUS','库内有同型号的多个 STEP 候选')
            return path
        except FileNotFoundError:
            raise Stop('NOT_FOUND','索引已登记，但对应文件不存在') from None

    def get_parameters(self, item):
        ref = item.get('dimensions_mm')
        require(item.get('rule')=='mcslc-r01' and item['model_number']==TARGET and
                isinstance(ref,dict) and set(ref)=={'D','d1','d2','L'} and
                all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in ref.values()),
                'UNVERIFIED','缺少适用规则或独立规格数据')
        return ref


class Engine:
    """One worker per session. Only an unresolvable Windows home gets a fallback."""
    BUILD = 'T003-C01-R03'
    FLAGS = ('USERPROFILE','HOMEPATH','HOMEDRIVE','APPDATA','LOCALAPPDATA',
             'TEMP','TMP','SYSTEMROOT','PATH')

    def __init__(self):
        self.proc = None
        self.timeout = float(os.getenv('MISUMI_CAD_TIMEOUT','30'))
        require(0<self.timeout<=120,'SYSTEM_ERROR','CAD 超时参数应大于 0 且不超过 120 秒')
        self.logs = APP.parent/'logs'

    def audit(self, event, **data):
        # Never persist environment values, raw stderr, input, CAD paths or exception text.
        safe_path(self.logs,APP.parent,True).mkdir(exist_ok=True)
        log = safe_path(self.logs/'cad_start.jsonl',APP.parent,True)
        record = dict(timestamp=datetime.datetime.now().astimezone().isoformat(),
                      build=self.BUILD, service_pid=os.getpid(), event=event,
                      role=self.role, child_pid=self.proc.pid if self.proc else None, **data)
        line = (json.dumps(record,separators=(',',':'))+'\n').encode('ascii')
        with log.open('ab',buffering=0) as f:
            if f.write(line)!=len(line):
                raise OSError('CAD audit failed')

    @staticmethod
    def collect(proc, results):
        try:
            for line in proc.stdout:
                if line.startswith(b'MCP_CAD_RESULT '):
                    results.put(line[len(b'MCP_CAD_RESULT '):])
        finally:
            results.put(None)

    @staticmethod
    def drain(stream, tail):
        while chunk := stream.read1(4096):
            tail[:] = (tail + chunk)[-8192:]

    @staticmethod
    def classify(tail):
        if b"ModuleNotFoundError: No module named 'Part'" in tail:
            return 'PART_NOT_FOUND'
        if b"ModuleNotFoundError: No module named 'FreeCAD'" in tail:
            return 'FREECAD_NOT_FOUND'
        if b'DLL load failed' in tail:
            return 'DLL_LOAD_FAILED'
        for tag in ('ModuleNotFoundError','PermissionError','FileNotFoundError',
                    'ImportError','OSError','RuntimeError','SyntaxError','MemoryError'):
            if tag.encode('ascii')+b':' in tail:
                return tag
        return 'UNCLASSIFIED' if tail else 'NO_STDERR'

    def spawn(self,role,env=None):
        self.role=role
        self.started=time.monotonic()
        self.first=True
        self.tail=bytearray()
        self.readers=[]
        flags={k:bool(os.getenv(k)) for k in self.FLAGS}
        self.audit('launch',env_present=flags,private_profile=env is not None)
        try:
            self.proc=subprocess.Popen(
                [sys.executable,'-I','-B','-X','utf8',str(APP/'cad_worker.py')],
                cwd=APP, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                stderr=subprocess.PIPE, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError as ex:
            self.audit('launch_failed',winerror=getattr(ex,'winerror',None),errno=ex.errno)
            raise
        self.results=queue.SimpleQueue()
        for func,args in ((self.collect,(self.proc,self.results)),
                          (self.drain,(self.proc.stderr,self.tail))):
            t=threading.Thread(target=func,args=args,daemon=True)
            t.start()
            self.readers.append(t)
        self.audit('started',private_profile=env is not None)

    def close(self,reason='service_stop'):
        p=self.proc
        if p is None:
            return
        forced=False
        try:
            if p.poll() is None and reason in ('eof','pipe_error'):
                # EOF may precede a real exit code by a few milliseconds.
                try:
                    p.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    pass
            if p.poll() is None:
                forced=True
                p.kill()
            code=p.wait(timeout=5)
            for t in self.readers:
                t.join(timeout=1)
            self.audit('exit',reason=reason,termination='cleanup' if forced else 'process',
                       exit_code=None if forced else code,cleanup_code=code if forced else None,
                       stderr_class=self.classify(self.tail),
                       elapsed_ms=round((time.monotonic()-self.started)*1000,3))
        finally:
            self.proc=None
            for stream in (p.stdin,p.stdout,p.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
            self.tail.clear()

    def start(self):
        env=None
        if os.name=='nt' and not (os.getenv('USERPROFILE') or os.getenv('HOMEPATH')):
            # The installer provisions this private sibling of the audit files.
            home=safe_path(self.logs/'cad-home',APP.parent)
            require(home.is_dir(),'SYSTEM_ERROR','缺少 CAD 专用用户目录')
            # One owner for the deployment, including concurrent server instances.
            # The marker only gates the empty-input control, never a real check.
            marker=safe_path(self.logs/'cad_probe_R03.once',APP.parent,True)
            try:
                with marker.open('xb'):
                    pass
            except FileExistsError:
                require(safe_path(marker,APP.parent).is_file(),
                        'SYSTEM_ERROR','CAD 启动对照标记无效')
            else:
                self.spawn('baseline_probe')
                self.proc.stdin.close()  # Import only. No model path is sent.
                try:
                    self.proc.wait(timeout=min(8.,self.timeout))
                except subprocess.TimeoutExpired:
                    self.close('probe_timeout')
                    raise Stop('SYSTEM_ERROR','CAD 启动对照超时，未执行模型核验') from None
                self.close('probe_complete')
            env=dict(os.environ,USERPROFILE=str(home))
        self.spawn('worker',env)

    def check(self, path, measure):
        reason='startup_error'
        try:
            if self.proc is None or self.proc.poll() is not None:
                self.close('previous_exit')
                self.start()
            reason='pipe_error'
            msg=json.dumps({'path':str(path),'measure':measure})+'\n'
            self.proc.stdin.write(msg.encode('ascii'))
            self.proc.stdin.flush()
            data=self.results.get(timeout=self.timeout)
            if data is None:
                reason='eof'
                raise RuntimeError('CAD worker ended')
            reason='invalid_result'
            result=json.loads(data)
            if not isinstance(result,dict):
                raise ValueError('Invalid CAD reply')
            if self.first:
                reason='audit_error'
                self.audit('first_result',cad_error='error' in result,
                           elapsed_ms=round((time.monotonic()-self.started)*1000,3))
                self.first=False
            return result
        except queue.Empty:
            self.close('timeout')
            raise Stop('SYSTEM_ERROR','FreeCAD 子进程超时，已停止，下次调用将重新启动') from None
        except Stop:
            self.close(reason)
            raise
        except Exception:
            self.close(reason)
            raise Stop('SYSTEM_ERROR','FreeCAD 子进程异常，下次调用将重新启动') from None


def digest(blob):
    return hashlib.sha256(blob).hexdigest().upper()


class Service:
    def __init__(self):
        self.root = project_root()
        self.task = self.root / '00-AI管理' / '任务记录' / 'T002'
        safe_path(APP, self.task)
        self.lib = LocalProvider(self.root,self.task)
        self.logdir = Path(os.getenv('MISUMI_LOG_DIR',APP.parent/'logs'))
        self.engine = Engine()

    def log(self, entry):
        directory = safe_path(self.logdir,self.task,True)
        directory.mkdir(exist_ok=True,parents=True)
        log = safe_path(directory/'calls.jsonl',self.task,True)
        record = json.dumps(entry,ensure_ascii=False,allow_nan=False,separators=(',',':'))
        with log.open('ab',buffering=0) as stream:
            buf = (record+'\n').encode('utf-8')
            if stream.write(buf) != len(buf):
                raise OSError('log write')

    def run(self, tool, args):
        start = time.perf_counter()
        r = {'tool':tool, 'timestamp':datetime.datetime.now().astimezone().isoformat(),
             'verified':False,'source':self.lib.get_source_info(),'status':'SYSTEM_ERROR',
             'path':None,'sha256':None,'measurements_mm':None}
        try:
            key = TOOLS[tool][0]
            require(isinstance(args,dict) and set(args)=={key} and type(args[key]) is str,
                    'INVALID_INPUT','仅接受一个完整型号参数')
            number = args[key].strip()
            require(MODEL_RE.fullmatch(number),'INVALID_INPUT','无效型号，不接受文件路径')
            r.update(model_number=number,model_id=number)
            self.verify(r)
        except Stop as exc:
            r.update(status=exc.status,message=exc.message,verified=False)
        except Exception as exc:
            r.update(status='SYSTEM_ERROR',message='系统检查失败，请确认索引和本地运行环境',
                     exception=type(exc).__name__,verified=False)
        r['elapsed_ms'] = round((time.perf_counter()-start)*1000,3)
        try:
            self.log(r)
        except Exception:
            r.update(status='SYSTEM_ERROR',verified=False,message='调用记录写入失败，未放行模型')
        return r

    def verify(self, r):
        tool = r['tool']
        number = r['model_number']
        lookup_start = time.perf_counter()
        item = self.lib.search(number)
        path = self.lib.get_model(item)
        r.update(path=str(path),brand='MISUMI',category='标准孔双膜片联轴器')
        require(path.stat().st_size <= 8*1024*1024,'FORMAT_ERROR','文件超出本版范围')
        raw = path.read_bytes()
        h = digest(raw)
        r.update(sha256=h)
        require(h==str(item.get('sha256','')).upper(),'FILE_CHANGED','指纹与登记不符，停止核验')
        r['lookup_ms'] = round((time.perf_counter() - lookup_start)*1000,3)
        if tool == 'find_model':
            r.update(status='FOUND',message='已唯一定位，尚未完成几何核验')
            return
        try:
            r.update(read_step(raw))
        except (InvalidStep,UnicodeError,ValueError,IndexError,KeyError) as exc:
            raise Stop('FORMAT_ERROR',str(exc) if type(exc) is InvalidStep else 'STEP 结构无法解析') from None
        require(r['internal_model']==r['product_name']==number,
                'MODEL_MISMATCH','STEP 总成型号或名称与目标不一致')
        measure = tool != 'inspect_model'
        if measure:
            ref = self.lib.get_parameters(item)
            r.update(reference_mm=ref,rule=item['rule'],cad_tolerance_mm=float(LIMIT))
        started = time.perf_counter()
        report = self.engine.check(path,measure)
        r['cad_ms'] = round((time.perf_counter()-started)*1000,3)
        require(self.lib.get_model(item)==path and digest(path.read_bytes())==h,
                'FILE_CHANGED','测量期间原文件发生变化')
        if 'error' in report:
            r.update(solid_count=report.get('solid_count'),valid_closed=report.get('valid_closed',False))
            raise Stop(report['error'],report['reason'])
        require(report['solid_count']==3 and report['valid_closed'] is True,
                'GEOMETRY_ERROR','实体核验未通过')
        r.update(report)
        if not measure:
            r.update(status='INSPECTED',message='文件、总成型号和实体通过，尚未比较关键尺寸')
            return
        actual = r['measurements_mm']
        require(set(actual)==set(ref) and all(math.isfinite(v) and v>0 for v in actual.values()),
                'UNVERIFIED','尺寸缺失或数值无效')
        deltas = {k:abs(Decimal(str(actual[k]))-Decimal(str(ref[k]))) for k in ref}
        failed = [k for k,d in deltas.items() if d>LIMIT]
        r.update(abs_diff_mm={k:float(v) for k,v in deltas.items()}, failed_dimensions=failed)
        require(not failed,'DIMENSION_MISMATCH','名义尺寸不一致：'+', '.join(failed))
        r.update(status='PASS',verified=True,
                 message='型号、STEP AP214、毫米单位、实体验证及四项 CAD 名义尺寸均符合基准。')
