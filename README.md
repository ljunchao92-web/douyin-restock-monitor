# RestockMonitor · 抖音商品上架监控

盯一个抖音商品（商品详情页 / 团购卡），**一旦从「已下架」变成「立即购买」就立刻推送到微信**。

写这个是因为抢购（比如首发数码产品）时靠人刷新根本来不及：页面从「已下架」翻成「可购买」往往只有几秒的窗口。程序每 15 秒轮询一次接口，靠**按钮文案变化**判断上架，比盯页面可靠。

## 原理

不是解析 HTML，而是直接打商品卡的接口：

```
POST https://haohuo.jinritemai.com/aweme/v2/shop/promotion/pack/h5/
```

从返回的 JSON 里读：

```
promotion_h5.footer_data.big_button_list[0].text_info.content
```

这个字段就是页面底部那颗大按钮的文字：

| 按钮文案 | 含义 |
| --- | --- |
| `已下架` / `已售罄` / `已抢光` / `未开售` / `即将开售` | 还没开卖 |
| `立即购买` / `加入购物车` 等 | **已开卖 → 触发通知** |

状态只在**发生变化**时通知，所以不会反复轰炸你。价格从 `promotion_h5.basic_info_data.price_info.price.min_price` 读，标题从 `title_info.title` 读。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `douyin-monitor.py` | 监控主体。轮询 + 状态判断 + 多渠道通知 |
| `update-signature.py` | 更新签名。把新抓到的 url / body / cookie 写回配置 |
| `notify-test.py` | 通知通道自测。带一个网页，可以分别测手机推送 / 微信群 |
| `config.example.json` | 配置模板，复制成 `douyin-watch.json` 后填自己的值 |

## 快速开始

### 1. 环境

只需要 Python 3.8+，**不用装任何第三方库**（全部用标准库 `urllib` / `json` / `smtplib`）。

```bash
python --version
```

### 2. 放配置

程序默认在 `%LOCALAPPDATA%\RestockMonitor\` 下读写，把文件放进去：

```
%LOCALAPPDATA%\RestockMonitor\
├─ douyin-monitor.py
├─ douyin-watch.json      ← 由 config.example.json 复制改名
└─ logs\  data\          ← 自动创建
```

```bash
copy config.example.json "%LOCALAPPDATA%\RestockMonitor\douyin-watch.json"
```

### 3. 填配置

`douyin-watch.json` 里必须填的是这三个（`url` / `body` / `cookie`，靠抓包获得，见下一节）：

```json
{
  "product_id": "商品 ID",
  "promotion_id": "促销 ID",
  "title": "商品名称",
  "share_url": "https://v.douyin.com/xxxx/",
  "url": "抓包得到的完整请求 URL（必须带 a_bogus）",
  "body": "抓包得到的请求体",
  "cookie": "抓包得到的 Cookie",
  "poll_interval": 15,
  "alert": { ... }
}
```

### 4. 跑起来

```bash
python douyin-monitor.py
```

日志会同时打到屏幕和 `logs\douyin-monitor.log`。

## 抓包（最关键的一步）

抖音的接口要求 `a_bogus` 签名和有效 `cookie`，签名跟客户端绑定，**不能凭空生成，只能抓**。

1. 手机用 Stream / Charles 之类工具抓包（需要装证书）
2. 打开目标商品页，在抓包记录里找 `pack/h5` 这条请求
3. 把 **URL、Body、Cookie** 三样复制到配置里

**注意：URL 里不能带 `msToken`。** 带了 msToken 的签名绑定在接收它的那个客户端上，换地方用必然返回 0 字节。正确做法是手机**无痕模式**打开商品页，重新抓一条不带 msToken 的。

签名会过期（一般几天到几周）。过期后的表现是请求失败或返回 `status_code != 0`，程序会：

- 连续失败 5 次 → 推送告警「凭证已失效，需要重新抓包」
- 连续失败 10 次 → 自动降频到 5 分钟一次，不再无意义刷接口
- 之后每小时重复提醒一次，避免只提醒一次就彻底失联

更新签名用 `update-signature.py`，它会把新抓到的内容直接写回配置，不用手改 JSON。

## 通知通道

三个通道可以同时开，按顺序尝试，任意一个成功就算送达：

| 通道 | 说明 |
| --- | --- |
| **PushPlus** | 推送到微信服务号，最省事。去 [pushplus.plus](https://www.pushplus.plus) 拿 token 填进 `alert.pushplus.token`。支持带图片（`template=html`） |
| **邮件** | QQ 邮箱等 SMTP。`auth_code` 填**授权码**，不是登录密码 |
| **3Q 转发** | 通过本机 3Q 客户端的 http 服务端直接发到指定微信群，最快（无第三方中转） |

3Q 通道的接口：

```
POST http://127.0.0.1:3008/api
{"type":105,"data":{"to_wxid":"xxx@chatroom","content":"消息内容"},"robot_wxid":""}
```

程序每 5 分钟 TCP 探测一次这个端口，发现 3Q 挂了会**主动告警**（走别的通道），因为 3Q 断开后微信通道就断了、且它不能自己恢复。

> `json.dumps` 必须带 `ensure_ascii=False`，否则中文会被转成 `\u4ef7\u683c` 这种转义，3Q 不解析，群里直接显示乱码。

## 已知限制

- **只适用于「按钮文案会变」的商品卡**。有些商品用的是别的模板（没有 `big_button_list`），这种读不到状态
- 签名和 cookie 会过期，需要定期重新抓包，这是抖音风控决定的，绕不过去
- 轮询间隔别设太小。默认 15 秒，设到 3 秒以下容易被风控
- 只在 Windows 上验证过（依赖 `%LOCALAPPDATA%` 路径）

## 免责声明

仅供个人在自己有权访问的页面上做信息提醒使用。请遵守目标网站的服务条款，控制请求频率。因使用本工具产生的任何后果由使用者自行承担。

## License

MIT
