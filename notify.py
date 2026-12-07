# 推送：可选。设置环境变量 SCT_KEY（Server酱 SendKey）即推微信；不设只写日志。
import os, json, urllib.request, urllib.parse
def push(text, src='a1grab'):
    key = os.environ.get('SCT_KEY', '').strip()
    if not key:
        print('[push skipped, no SCT_KEY]', text.replace('\n', ' | '), flush=True); return 'none'
    title = text.strip().splitlines()[0].lstrip('#').strip()[:32] or src
    data = urllib.parse.urlencode({'title': title, 'desp': text}).encode()
    try:
        urllib.request.urlopen(f'https://sctapi.ftqq.com/{key}.send', data=data, timeout=15).read()
        return 'sct'
    except Exception as e:
        print('push failed', e, flush=True); return 'error'
