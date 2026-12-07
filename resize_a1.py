#!/usr/bin/env python3
# A1 原地升配重试：运行中改规格（不关机、不删机），参考社区常见做法：
#  每轮先试 4/24，没货且当前 <3 核再试 3/18；轮间隔 300s+0~60s 随机；两次调用至少隔 125s；
#  429 退避翻倍（最多 1800s）；LimitExceeded/鉴权/参数错误立即停并通知；到 4/24 自动停。
import oci, json, time, random, datetime, sys, os, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import notify
except Exception:
    notify = None

D = os.path.dirname(os.path.abspath(__file__))
LOG = D + '/resize.log'
ST = D + '/resize_state.json'
IID = os.environ.get('A1_INSTANCE_ID') or json.load(open(D + '/params.json'))['instance_id']
GOAL = (4, 24)
STEP = (3, 18)
BASE, JIT, GAP, MAXB = 300, 60, 125, 1800

def bj():
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')

def log(s):
    line = f'{bj()} 北京 {s}'
    print(line, flush=True)
    with open(LOG, 'a') as f: f.write(line + '\n')

def push(s):
    log('推送: ' + s)
    if notify:
        try: notify.push(s, 'a1grab')
        except Exception as e: log(f'推送失败 {e}')

def load():
    try: return json.load(open(ST))
    except Exception: return {'tries': 0, 'state': 'running'}

def save(st): json.dump(st, open(ST, 'w'), ensure_ascii=False)

# ---- 每小时汇总卡 ----
H = {'n': 0, 'cap': 0, 'rate': 0, 'nofx': 0, 'qerr': 0, 'notrun': 0, 'last': ''}
NEXT_HOUR = [0]
SPEC = ['?']
def hkey():
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).strftime('%Y-%m-%d %H')
def hourly(force=False):
    k = hkey()
    if not NEXT_HOUR[0]: NEXT_HOUR[0] = k; return
    if k == NEXT_HOUR[0] and not force: return
    st2 = load()
    parts = [f'本小时提交 {H["n"]} 次（累计 {st2.get("tries",0)}）']
    if H['cap']: parts.append(f'没容量 {H["cap"]}')
    if H['rate']: parts.append(f'限流 429 {H["rate"]}')
    if H['nofx']: parts.append(f'受理但没生效 {H["nofx"]}')
    if H['qerr']: parts.append(f'查询实例失败 {H["qerr"]}')
    if H['notrun']: parts.append(f'实例不在运行跳过 {H["notrun"]}')
    txt = f'【A1 升配 每小时】{NEXT_HOUR[0]}:00–{k[-2:]}:00 北京\n当前 {SPEC[0]}，目标 4核/24G\n' + '，'.join(parts)
    if H['last']: txt += f'\n最近一次：{H["last"][:120]}'
    txt += '\n机器一直开着，不关机。'
    push(txt)
    for x in H: H[x] = 0 if x != 'last' else ''
    NEXT_HOUR[0] = k
def zz(sec):
    end = time.time() + sec
    while time.time() < end:
        time.sleep(min(60, max(1, end - time.time()))); hourly()

cfg = oci.config.from_file()
cc = oci.core.ComputeClient(cfg, timeout=(20, 60))

def cur():
    i = cc.get_instance(IID).data
    return i.lifecycle_state, float(i.shape_config.ocpus), float(i.shape_config.memory_in_gbs)

def attempt(o, m):
    """返回 'ok' / 'cap' / 'rate' / 'fatal:<msg>'"""
    try:
        cc.update_instance(IID, oci.core.models.UpdateInstanceDetails(
            shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(ocpus=o, memory_in_gbs=m)))
    except oci.exceptions.ServiceError as e:
        msg = f'{e.status} {e.code} {e.message}'
        if e.status == 429: return 'rate', msg
        if 'capacity' in (e.message or '').lower() or e.status >= 500: return 'cap', msg
        return 'fatal', msg
    except Exception as e:
        return 'cap', f'网络/其他 {e}'
    # 接受后等实例回到 RUNNING 并确认规格
    t0 = time.time()
    while time.time() - t0 < 1200:
        time.sleep(20)
        try:
            ls, co, cm = cur()
        except Exception:
            continue
        if ls == 'RUNNING' and co >= o and cm >= m: return 'ok', f'{co:g}核/{cm:g}G RUNNING'
        if ls == 'RUNNING' and time.time() - t0 > 120 and co < o: return 'cap', f'已受理但未生效，仍 {co:g}核/{cm:g}G'
    return 'cap', '受理后 20 分钟未确认'

st = load()
if st.get('state') == 'done':
    log('已完成，退出'); sys.exit(0)
log('启动：A1 原地升配重试，目标 4核/24G')
backoff = BASE
while True:
    try:
        ls, co, cm = cur()
    except Exception as e:
        log(f'查询实例失败 {e}'); H['qerr'] += 1; H['last'] = f'查询实例失败 {e}'; zz(BASE); continue
    SPEC[0] = f'{co:g}核/{cm:g}G {ls}'
    hourly()
    if co >= GOAL[0] and cm >= GOAL[1]:
        st['state'] = 'done'; save(st)
        push(f'【A1 升配成功】实例 已是 {co:g}核/{cm:g}G，状态 {ls}，升配脚本已自动停止。IP 不变。')
        break
    if ls != 'RUNNING':
        log(f'实例状态 {ls}，不动，等下一轮'); H['notrun'] += 1; H['last'] = f'实例状态 {ls}'
        if H['notrun'] == 1: push(f'【A1 升配 注意】实例 当前状态 {ls}（不是运行中），脚本不动它，只等它恢复。')
        zz(BASE); continue
    targets = [GOAL] + ([STEP] if co < STEP[0] else [])
    stop = False; rated = False
    for i, (o, m) in enumerate(targets):
        if i: zz(GAP)
        st['tries'] = st.get('tries', 0) + 1; st['last'] = bj(); save(st)
        r, msg = attempt(o, m)
        log(f'第{st["tries"]}次 试 {o}核/{m}G（当前 {co:g}/{cm:g}）→ {r} {msg}')
        H['n'] += 1; H['last'] = f'试 {o}核/{m}G → {msg}'
        if r == 'cap': H['nofx' if '受理' in msg else 'cap'] += 1
        if r == 'rate': H['rate'] += 1
        if r == 'cap' and '受理' in msg: push(f'【A1 升配 注意】试 {o}核/{m}G：{msg}。机器照常运行。')
        if r == 'ok':
            if (o, m) != GOAL:
                push(f'【A1 升配进展】实例 已升到 {o}核/{m}G，继续抢 4核/24G。')
            break
        if r == 'rate': rated = True; break
        if r == 'fatal':
            st['state'] = 'stopped'; st['err'] = msg; save(st)
            push(f'【A1 升配停止】遇到非容量错误：{msg[:150]}。机器未改动，等你处理。')
            stop = True; break
    if stop: break
    backoff = min(backoff * 2, MAXB) if rated else BASE
    zz(backoff + random.randint(0, JIT))
