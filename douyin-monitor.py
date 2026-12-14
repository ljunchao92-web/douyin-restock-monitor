"""抖音商品上架/补货监控
原理：POST /aweme/v2/shop/promotion/pack/h5/ 取商品卡数据，
      读 promotion_h5.footer_data.big_button_list[0].text_info.content
      「已下架」= 未开卖，变成「立即购买」等 = 已上架
状态变化时通过 3Q转发 发微信群。
"""
import urllib.request, urllib.parse, json, time, os, sys, datetime

BASE = os.path.join(os.environ['LOCALAPPDATA'], 'RestockMonitor')
CFG = os.path.join(BASE, 'douyin-watch.json')
LOG = os.path.join(BASE, 'logs', 'douyin-monitor.log')
STATE = os.path.join(BASE, 'data', 'douyin-state.json')

os.makedirs(os.path.dirname(LOG), exist_ok=True)
os.makedirs(os.path.dirname(STATE), exist_ok=True)

UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) '
      'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.5.2 Mobile/15E148 Safari/604.1')

# 视为「未开卖」的按钮文案
OFF_SALE = ('已下架', '已售罄', '已抢光', '商品已下架', '已结束', '未开售', '即将开售')


def log(msg):
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f'[{ts}] {msg}'
    try:
        print(line, flush=True)
    except Exception:
        pass  # pythonw 下没有 stdout
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def load_cfg():
    with open(CFG, encoding='utf-8') as f:
        return json.load(f)


def http_post(url, body, cookie, timeout=20):
    h = {'User-Agent': UA, 'Accept': 'application/json, text/plain, */*',
         'Content-Type': 'application/x-www-form-urlencoded',
         'Origin': 'https://haohuo.jinritemai.com',
         'Referer': 'https://haohuo.jinritemai.com/',
         'Cookie': cookie}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=body.encode('utf-8'), headers=h, method='POST')
    r = opener.open(req, timeout=timeout)
    return r.read().decode('utf-8', 'replace')


def fetch_status(cfg):
    """返回 (button_text, price_text, error, title)"""
    fallback_title = cfg.get('title', '')
    try:
        txt = http_post(cfg['url'], cfg['body'], cfg['cookie'])
    except Exception as e:
        return None, None, f'{type(e).__name__}: {e}', fallback_title
    if not txt:
        return None, None, 'EMPTY_RESPONSE（签名或凭证可能已过期）', fallback_title
    try:
        j = json.loads(txt)
    except Exception as e:
        return None, None, f'JSON解析失败: {e}', fallback_title
    if j.get('status_code') != 0:
        return None, None, f"status_code={j.get('status_code')} {j.get('status_msg') or ''}", fallback_title
    ph = j.get('promotion_h5') or {}
    bi = ph.get('basic_info_data') or {}
    btns = ((ph.get('footer_data') or {}).get('big_button_list') or [])
    btn = (btns[0].get('text_info', {}).get('content') if btns else None) or ''
    price = (((bi.get('price_info') or {}).get('price') or {}).get('min_price')) or ''
    title = ((bi.get('title_info') or {}).get('title')) or fallback_title
    return btn, price, None, title


def _img_src(img):
    """把配置里的图片转成 <img src> 能用的形式：
    - http(s) 开头 → 直接用
    - 本地文件路径 → 读出来转 base64 data URI
    """
    if img.lower().startswith(('http://', 'https://')):
        return img
    if os.path.exists(img):
        import base64, mimetypes
        mime = mimetypes.guess_type(img)[0] or 'image/png'
        with open(img, 'rb') as f:
            b64 = base64.b64encode(f.read()).decode('ascii')
        return f'data:{mime};base64,{b64}'
    return None


def build_html(text, img):
    """把纯文本通知转成带图片的 HTML（PushPlus template=html）"""
    import html as h
    body = h.escape(text).replace('\n', '<br>')
    src = _img_src(img)
    parts = [f'<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',sans-serif;'
             f'font-size:15px;line-height:1.6">{body}</div>']
    if src:
        parts.append(f'<div style="margin-top:12px"><img src="{src}" '
                     f'style="max-width:100%;border-radius:8px"></div>')
    return ''.join(parts)


def resolve_q3(cfg):
    """解析 3Q 转发配置。

    群 id 以「换群.bat / switch-group.ps1」为准 —— 它改写的是 config.json 里
    alert.q3.to_wxid。这里每次通知时实时读取，所以换群后无需重启本程序。
    读不到时回退到 douyin-watch.json 自己的 alert.q3。
    """
    q3 = dict((cfg.get('alert') or {}).get('q3') or {})
    shared = os.path.join(BASE, 'config.json')
    try:
        with open(shared, encoding='utf-8-sig') as f:
            sq = ((json.load(f).get('alert') or {}).get('q3') or {})
        if sq.get('to_wxid'):
            q3['to_wxid'] = sq['to_wxid']
        if sq.get('url'):
            q3['q3_url'] = sq['url']
        if 'robot_wxid' in sq:
            q3['robot_wxid'] = sq['robot_wxid']
    except Exception:
        pass  # config.json 不存在或损坏时，用 douyin-watch.json 的值
    return q3


def q3_alive(q3_url, timeout=3):
    """TCP 探测 3Q 接口端口是否在监听（不实际发请求，无副作用）"""
    try:
        import socket
        u = urllib.parse.urlparse(q3_url or 'http://127.0.0.1:3008/api')
        host, port = u.hostname or '127.0.0.1', u.port or 3008
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def notify(cfg, text, with_image=False, skip_q3=False):
    """发送通知：PushPlus 微信推送 / 邮件 / 3Q 转发，按配置依次尝试"""
    a = cfg.get('alert') or {}
    sent = False

    # ---- PushPlus（微信推送）----
    pp = a.get('pushplus') or {}
    if pp.get('enabled') and pp.get('token') and not str(pp.get('token', '')).startswith('YOUR_'):
        try:
            content, template = text, 'txt'
            img = (pp.get('image') or '').strip()
            if with_image and img:
                content = build_html(text, img)
                template = 'html'
            payload = json.dumps({
                'token': pp['token'],
                'title': '【抖音上架提醒】' + cfg.get('title', ''),
                'content': content,
                'template': template
            }).encode('utf-8')
            req = urllib.request.Request('https://www.pushplus.plus/send', data=payload,
                                         headers={'Content-Type': 'application/json'}, method='POST')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            r = opener.open(req, timeout=15)
            resp = r.read().decode('utf-8', 'replace')
            try:
                ok = json.loads(resp).get('code') == 200
            except Exception:
                ok = False
            if ok:
                log(f'PushPlus 推送成功 -> {resp[:100]}')
                sent = True
            else:
                log(f'PushPlus 推送失败: {resp[:200]}')
        except Exception as e:
            log(f'PushPlus 推送异常: {type(e).__name__}: {e}')

    # ---- 邮件 ----
    em = a.get('email') or {}
    if em.get('enabled') and em.get('auth_code') and not str(em.get('auth_code', '')).startswith('YOUR_'):
        try:
            import smtplib
            from email.mime.text import MIMEText
            from email.header import Header
            msg = MIMEText(text, 'plain', 'utf-8')
            msg['Subject'] = Header('【抖音上架提醒】' + cfg.get('title', ''), 'utf-8')
            msg['From'] = em['from']
            msg['To'] = em['to']
            if em.get('ssl', True):
                s = smtplib.SMTP_SSL(em.get('server', 'smtp.qq.com'), int(em.get('port', 465)), timeout=20)
            else:
                s = smtplib.SMTP(em.get('server', 'smtp.qq.com'), int(em.get('port', 587)), timeout=20)
                s.starttls()
            s.login(em['from'], em['auth_code'])
            s.sendmail(em['from'], [x.strip() for x in em['to'].split(',') if x.strip()], msg.as_string())
            s.quit()
            log(f'邮件已发送 -> {em["to"]}')
            sent = True
        except Exception as e:
            log(f'邮件发送失败: {type(e).__name__}: {e}')

    # ---- 3Q 转发（微信）----
    # 接口文档：POST {q3_url}  {"type":105,"data":{"to_wxid","content"},"robot_wxid":""}
    # 群 id 以换群工具（switch-group.ps1 → config.json）为准
    q3 = resolve_q3(cfg)
    if skip_q3:
        pass  # 3Q 通道本身出问题时，不能再依赖它发消息
    elif q3.get('enabled') and q3.get('to_wxid'):
        # 必须 ensure_ascii=False：否则中文会变成 \uXXXX 转义，
        # 3Q 不解析转义，群里直接显示一堆 \u4ef7\u683c 这样的代码
        payload = json.dumps({
            'type': 105,
            'data': {'to_wxid': q3['to_wxid'], 'content': text},
            'robot_wxid': q3.get('robot_wxid') or '',
        }, ensure_ascii=False).encode('utf-8')
        try:
            req = urllib.request.Request(q3['q3_url'], data=payload,
                                         headers={'Content-Type': 'application/json'}, method='POST')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            r = opener.open(req, timeout=10)
            body = r.read().decode('utf-8', 'replace')
            log(f'微信通知已发送 -> {q3["to_wxid"]} | 响应 {body[:120]}')
            sent = True
        except Exception as e:
            log(f'微信通知失败（旧版 3Q 无 http 服务端）: {type(e).__name__}: {e}')

    if not sent:
        log('!! 通知未送达：所有通道都不可用或未启用，仅记录日志')
    return sent


def main():
    cfg = load_cfg()
    interval = max(3, int(cfg.get('poll_interval', 15)))
    log('=' * 56)
    log(f'抖音监控启动 | {cfg.get("title")} | 轮询 {interval}s')
    log(f'商品ID {cfg.get("product_id")} | 促销ID {cfg.get("promotion_id")}')

    prev_btn = None
    if os.path.exists(STATE):
        try:
            prev_btn = json.load(open(STATE, encoding='utf-8')).get('last_button')
            log(f'上次状态: {prev_btn!r}')
        except Exception:
            pass

    fail_streak = 0
    alerted_offline = False
    last_fail_alert = 0.0
    q3_down = False
    last_q3_check = 0.0
    while True:
        # ---- 3Q 转发通道健康检查（每 5 分钟一次）----
        # 3Q 挂了微信通道就断了，且它无法自动恢复（需要人工连微信、开转发窗口、启端口），
        # 所以这里只做「发现 + 告警」，不尝试重启。
        if time.time() - last_q3_check >= 300:
            last_q3_check = time.time()
            q3c = resolve_q3(cfg)
            if q3c.get('enabled'):
                alive = q3_alive(q3c.get('q3_url'))
                if alive and q3_down:
                    log('3Q 转发接口 已恢复，微信通道正常')
                    notify(cfg, '【抖音监控】3Q 转发接口已恢复，微信群通知恢复正常。', skip_q3=True)
                    q3_down = False
                elif not alive and not q3_down:
                    log('!! 3Q 转发接口 不可达（端口未监听），微信通道中断')
                    notify(cfg, '【抖音监控】3Q 转发接口不可达，微信群通知已中断。\n'
                                '请手动处理：打开 3Q → 连接微信 → 打开转发/转链窗口并保持不关 → '
                                '设置 → 右侧「http服务端」→ 点「启动端口」。', skip_q3=True)
                    q3_down = True

        btn, price, err, title = fetch_status(cfg)

        if err:
            fail_streak += 1
            now_ts = time.time()
            # 日志降噪：前 5 次逐条记，之后每 60 次记一条
            if fail_streak <= 5 or fail_streak % 60 == 0:
                log(f'!! 请求失败（连续 {fail_streak} 次）: {err}')
            # 告警：第 5 次首发，之后每 60 分钟重复提醒，避免只提醒一次就失联
            if fail_streak >= 5 and (fail_streak == 5 or now_ts - last_fail_alert >= 3600):
                mins = int(fail_streak * interval / 60)
                notify(cfg, f'【抖音监控】凭证已失效，已连续失败 {fail_streak} 次（约 {mins} 分钟）。\n'
                            f'需要重新抓包更新 a_bogus / cookie，否则监控等于停止工作。')
                last_fail_alert = now_ts
            # 熔断降频：连续失败 10 次后改为 5 分钟一次，不再无意义刷接口
            time.sleep(300 if fail_streak >= 10 else interval)
            continue

        if fail_streak >= 3:
            log(f'已恢复（此前连续失败 {fail_streak} 次）')
        fail_streak = 0
        last_fail_alert = 0.0

        if btn != prev_btn:
            is_off = any(k in (btn or '') for k in OFF_SALE)
            log(f'状态变化: {prev_btn!r} -> {btn!r}（{"未开卖" if is_off else "可购买"}）价格={price!r}')
            if prev_btn is not None and not is_off:
                msg = (f'【抖音上架提醒】{title}\n'
                       f'按钮：{btn}\n'
                       f'价格：{price}\n'
                       f'链接：{cfg.get("share_url") or "https://v.douyin.com/"}')
                notify(cfg, msg, with_image=True)
                alerted_offline = False
            elif prev_btn is not None and is_off:
                log('回到未开卖状态')
            prev_btn = btn
            try:
                json.dump({'last_button': btn, 'updated': datetime.datetime.now().isoformat()},
                          open(STATE, 'w', encoding='utf-8'), ensure_ascii=False)
            except Exception:
                pass
        else:
            log(f'心跳 OK | 按钮={btn!r} 价格={price!r}')

        time.sleep(interval)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        log('手动停止')
    except Exception as e:
        log(f'致命错误: {type(e).__name__}: {e}')
        sys.exit(1)
