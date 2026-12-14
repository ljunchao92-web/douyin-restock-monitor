"""更新抖音监控的签名（a_bogus / body / cookie）

用法：
    python update-signature.py capture.json          # 只验证，不写入
    python update-signature.py capture.json --apply  # 验证通过后写入并提示重启

capture.json 格式（只需这三个字段，其余忽略）：
    {
      "url": "https://haohuo.jinritemai.com/aweme/v2/shop/promotion/pack/h5/?...&a_bogus=...",
      "body": "ui_params=...&promotion_ids=...",
      "cookie": "ttwid=...; s_v_web_id=..."
    }

验证通过判定：status_code == 0 且能读到按钮文案。
"""
import json
import os
import shutil
import sys
import urllib.parse
import urllib.request

BASE = os.path.join(os.environ['LOCALAPPDATA'], 'RestockMonitor')
CFG = os.path.join(BASE, 'douyin-watch.json')
BACKUP = os.path.join(BASE, 'douyin-watch.backup.json')

UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) '
      'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.5.2 Mobile/15E148 Safari/604.1')

OFF_SALE = ('已下架', '已售罄', '已抢光', '商品已下架', '已结束', '未开售', '即将开售')


def post(url, body, cookie, timeout=25):
    h = {
        'User-Agent': UA,
        'Accept': 'application/json, text/plain, */*',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Origin': 'https://haohuo.jinritemai.com',
        'Referer': 'https://haohuo.jinritemai.com/',
        'Cookie': cookie,
    }
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=body.encode('utf-8'), headers=h, method='POST')
    with op.open(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def ttwid_of(cookie):
    """从 cookie 串里取出 ttwid，用于判断是否复用了同一个匿名身份"""
    for part in str(cookie).split(';'):
        part = part.strip()
        if part.startswith('ttwid='):
            v = urllib.parse.unquote(part[6:])
            segs = v.split('|')
            return segs[1][:12] + '...' if len(segs) > 1 else v[:12] + '...'
    return ''


def verify(cap):
    missing = [k for k in ('url', 'body', 'cookie') if not str(cap.get(k, '')).strip()]
    if missing:
        return False, f'缺少字段: {", ".join(missing)}'
    if 'a_bogus=' not in cap['url']:
        return False, 'url 里没有 a_bogus，可能复制时被截断了'
    if 'msToken=' in cap['url']:
        return False, ('url 里带了 msToken —— 这种签名绑定在接收它的客户端上，换个地方用必然失败（0 字节）。'
                       '请重新抓一条【不带 msToken】的请求：手机无痕模式打开商品页，抓 pack/h5 那条。')
    if 'promotion_ids=' not in cap['body']:
        return False, 'body 里没有 promotion_ids，可能复制不完整'

    try:
        raw = post(cap['url'], cap['body'], cap['cookie'])
    except Exception as e:
        return False, f'请求异常 {type(e).__name__}: {e}'

    if not raw:
        return False, '空响应（0 字节）→ 签名无效或被风控'

    try:
        j = json.loads(raw)
    except Exception:
        return False, f'响应不是 JSON: {raw[:120]}'

    code = j.get('status_code')
    if code != 0:
        # 风控响应是 {"code":11001,"data":null,"msg":"...","st":11001}，没有 status_code 字段
        real = code if code is not None else j.get('code', j.get('st'))
        msg = j.get('status_msg') or j.get('msg') or ''
        hint = ''
        if real == 11001 or '网络不稳定' in str(msg):
            hint = '  ← 风控拦截（不是签名问题）：换手机 4G 热点再试，或继续等冷却'
        return False, f'code={real} msg={msg}{hint}'

    ph = j.get('promotion_h5') or {}
    btns = ((ph.get('footer_data') or {}).get('big_button_list') or [])
    btn = (btns[0].get('text_info', {}).get('content') if btns else None) or ''
    price = (((ph.get('basic_info_data') or {}).get('price_info') or {}).get('price') or {}).get('min_price') or ''
    title = (((ph.get('basic_info_data') or {}).get('title_info') or {}).get('title')) or ''
    is_off = any(k in btn for k in OFF_SALE)
    return True, (f'有效 | 按钮={btn!r}（{"未开卖" if is_off else "可购买"}）'
                  f' 价格={price!r} 标题={title[:30]!r}')


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    apply = '--apply' in sys.argv
    if not args:
        print(__doc__)
        return 1

    with open(args[0], encoding='utf-8') as f:
        cap = json.load(f)

    ok, info = verify(cap)
    print(('✅ ' if ok else '❌ ') + info)
    if not ok:
        print('\n未写入配置。请检查抓包内容后重试。')
        return 1

    if not apply:
        print('\n（仅验证，未写入。加 --apply 才会写入配置）')
        return 0

    cfg = json.load(open(CFG, encoding='utf-8'))

    # ---- 身份隔离检查 ----
    old_id = ttwid_of(cfg.get('cookie', ''))
    new_id = ttwid_of(cap['cookie'])
    print('\n--- 身份隔离 ---')
    print(f'  旧 ttwid: {old_id or "(无)"}')
    print(f'  新 ttwid: {new_id or "(无)"}')
    if new_id and new_id == old_id:
        print('  ⚠️ 本次复用了同一个匿名身份。建议每次抓包都开【新的无痕窗口】，')
        print('     这样每次换签名都换一个全新身份，无法被累积关联。')
    elif new_id:
        print('  ✅ 已切换到新的匿名身份，与上次无关联。')
    if 'ttwid' not in cap['cookie']:
        print('  ⚠️ cookie 里没有 ttwid，身份可能不完整。')

    shutil.copy2(CFG, BACKUP)
    print(f'\n已备份原配置 -> {BACKUP}')
    cfg['url'] = cap['url']
    cfg['body'] = cap['body']
    cfg['cookie'] = cap['cookie']
    json.dump(cfg, open(CFG, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print(f'已写入 {CFG}')
    print('下一步：重启任务')
    print("  Stop-ScheduledTask -TaskName 'DouyinMonitor'; Start-ScheduledTask -TaskName 'DouyinMonitor'")
    return 0


if __name__ == '__main__':
    sys.exit(main())
