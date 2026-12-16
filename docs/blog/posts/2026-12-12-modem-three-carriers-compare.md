---
date: 2026-12-12
categories:
  - 工具视频教程
slug: modem-three-carriers-compare
tags:
  - 光猫
  - 隐私
  - 电信
  - 联通
  - 移动
---

# 🎁 电信、联通、移动光猫都在采集吗？三家对照：同一套插件、另一套软探针，改桥接也不等于解决

![封面图](../../assets/images/2026-11-25-1.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 14px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

<div style="margin: 0 0 25px; text-align: center;">
  <a href="https://youtu.be/LdflraxfvEs?si=fYgGzxMLMP1JuaL_"
     target="_blank"
     rel="noopener noreferrer"
     class="md-button md-button--neutral"
     style="display: inline-flex; align-items: center; justify-content: center; gap: 8px; padding: 10px 24px; font-size: 0.85rem; border-radius: 20px; text-decoration: none; font-weight: bold; border: 1px solid rgba(0,0,0,0.1); transition: all 0.3s ease;">
    <span aria-hidden="true"
          style="display: inline-flex; align-items: center; justify-content: center; width: 1.4em; height: 1em; background-color: #ff0000; border-radius: 0.3em; flex: 0 0 auto;">
      <span style="display: block; width: 0; height: 0; margin-left: 0.08em; border-top: 0.27em solid transparent; border-bottom: 0.27em solid transparent; border-left: 0.44em solid #ffffff;"></span>
    </span>
    <span>立即观看完整视频</span>
  </a>
</div>

---

![联通光猫文章页首](images/01-unicom-bufanche-article-top.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 14px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[联通光猫也有隐藏插件？743 条规则抓 QQ 号、手机号和搜索词](https://bufanche.com/guides/cu-modem-cuinform-plugin/)，更新于 2026 年 12 月 10 日。对应视频为第 187 期。*

**本文要点：** 最近一个月，网友先后拆开了电信、移动、联通三家的光猫，「不翻车」分别做了第 156、159、187 期。本文把三家放在一起对照：哪些是同一套东西，哪些不是，证据到哪一步；然后整理普通人能做的几件事。结论先说：**电信和联通的采集插件是同一套代码；移动查到的是另一套「软探针」，目前没有公开证据表明移动也装了那两套。三家的共同点是，光猫在你家，管理权不在你手里，改成桥接也只解决一部分。**

<!-- more -->

---

## 📌 先说结论

| | 电信 | 联通 | 移动 |
| --- | --- | --- | --- |
| 公开拆解的设备 | 上海中兴 ZXHN G7615V2、浙江 ZN-XG120 | 联通定制中兴 F7610U-C | 诺基亚贝尔 G-140W-MD（2020）、中兴 F7005MV3（2024） |
| 采集程序 | 插件 `m01-b01-inner` | 插件 CuInform，**和电信是同一套代码**；另有任子行审计模块 | 「软探针」cmccdpi，**另一套 Java OSGi 插件** |
| 记录什么 | 默认从明文 HTTP 里抓手机号、IMEI、IMSI、经纬度等；设备清单 | 连接、DNS、明文 HTTP 网址和 Cookie、HTTPS 域名、设备清单；固件带 743 条按网站提取账号和搜索词的规则 | 域名、设备 MAC、时间、上下行流量、DNS 查询 |
| 上报方式 | 压缩后加密 | 加密 | **明文 HTTP，不加密** |
| 和实名宽带的关联 | 每条上报带光猫序列号和宽带注册码 LOID | 每条记录带光猫序列号和宽带账号标识 | 记录里有设备 MAC；公开分析没有写上报是否绑定宽带账号 |
| 任子行审计模块 | 只有早期线索，没有同等级的解密证据 | 有，规则库已被作者解开 | 没有找到公开证据 |
| 改桥接 | 有分析称电信内核模块在桥接下仍会剥开 PPPoE 继续解析 | 这台桥接后插件传不出去，但抓包点仍在网桥上 | 不翻车明说没有测 |

!!! warning "读之前先记住三点"
    * 这些都是网友对**少数几台设备、个别固件版本**的逆向分析，不是运营商公告，也不能直接套到你家那台光猫上。
    * 「代码里有这个能力」和「你家光猫此刻正在这样做」，是两件事。几篇分析都写明，普通用户家里的光猫现在开了哪些模块，作者并不知道。
    * 下文凡是写「推断」「没有找到证据」的地方，都还没有被证实。

---

## 🔎 事情是怎么来的

1. **2026 年 11 月 15 日**，「不翻车」发布移动光猫软探针的分析（第 156 期）。
2. **2026 年 11 月 17 日**，V2EX 一位网友从上海、浙江两台电信光猫的进程内存里，导出了隐藏插件 `m01-b01-inner` 解密后的源码。原帖后来被 V2EX 隐藏。作者在帖子最后问：其他省份、移动和联通有没有同类插件。
3. **2026 年 11 月 19 日**，「不翻车」发布电信插件的解读（第 159 期）。
4. **2026 年 11 月 25 日**，另一位网友在 GitHub 的 net4people/bbs 论坛（第 691 号帖）发布联通光猫的分析，回答了「联通」这一半，并多发现了一套任子行的审计模块。
5. **2026 年 12 月 10 日**，「不翻车」发布联通这期的图文和视频（第 187 期）。

![GitHub net4people/bbs 第 691 号帖页首](images/02-github-net4people-issue-691.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：联通分析的原始帖子，[GitHub net4people/bbs 第 691 号](https://github.com/net4people/bbs/issues/691)。摘要里写明，联通的 CuInform 是电信 `m01-b01-inner` 的直接对应物，并另外记录了一套任子行（Surfilter/RZX）的审计引擎。*

---

## 🟦 联通：一台光猫，两套采集

分析对象是一台联通定制的中兴 F7610U-C，固件 V1.2.0P1N23。作者拿到自家光猫的 root 后只读分析：复制文件、导出进程内存，带回电脑离线看。

![联通光猫的两套采集，以及 CuInform 与电信插件的对照](images/03-unicom-two-stacks-same-code-as-telecom.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车联通光猫图文](https://bufanche.com/guides/cu-modem-cuinform-plugin/)「一台光猫，两套采集」「CuInform 和电信插件是同一套代码」两节。*

### 第一套：联通自己的插件 CuInform

- 结构和电信的 `m01-b01-inner` 一样，都是 C 外壳加 Lua 5.3 业务代码。扫内网的 `pscan` 模块和电信那台**逐字节相同**，下载扫描器的地址也在电信的地址段里。
- 默认记录：每条连接、DNS 查询、明文 HTTP 的网址和 Cookie、HTTPS 握手时露出的域名、家里的设备清单。每条记录都带光猫序列号和宽带账号标识。
- 这台联通光猫**没有**电信那种内核模块。
- 服务器一条指令就能打开的功能包括：以 root 执行命令、远程换代码、网页跳转、断开连接、抓原始数据包、扫内网。

### 743 条规则：按网站找账号和搜索词

![联通插件固件里的 743 条规则](images/04-unicom-743-rules.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车联通光猫图文](https://bufanche.com/guides/cu-modem-cuinform-plugin/)「743 条规则：按网站找账号和搜索词」。*

固件里带一份 743 条规则的清单，按网站从明文请求里提取 QQ 号、手机串号、百度和 360 搜索词、淘宝用户名等。帖子点名了滴滴、12306、微信、微博，连联通自己的邮箱也有规则。

读这份清单时，原文提醒了三个前提：

1. **只对明文有效。** 走 HTTPS 的网站，插件只拿得到域名，账号和搜索词提取不出来。
2. **规则偏老。** 作者认为大约对应 2017 年前后的中文网站，但服务器随时能下发新规则。
3. **统计的是固件里那一份。** 这台光猫实际生效的规则由服务器下发，可能和固件里的不同。

### 第二套：任子行的审计模块

![联通光猫里任子行的审计模块](images/05-unicom-renzixing-audit.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车联通光猫图文](https://bufanche.com/guides/cu-modem-cuinform-plugin/)「第二套：任子行的审计模块」。*

- 任子行（深圳）的主业是网吧、酒店、公共场所的上网行为审计。光猫管理程序里的开关名直接叫 `RZXForAudit`。
- 固件里只有安装器，开机用明文 HTTP 去任子行的服务器领任务包，装进内存；重启后清空，再被装回来。
- 作者解开了加密的规则库，共 325 条。原文写明，没有一条针对攻击、木马、扫描，也没有一条针对 VPN、Tor 或翻墙流量；提取的是账号、手机串号、经纬度。上下线报告有 14 个字段，其中有身份证号和手机号。
- **数据去向：** 作者看到的最后一站是任子行的服务器。再往后是否进入公安系统，**作者没有抓到证据**，是按公安部第 82 号令和网络安全法第 21 条推断的。本文不把它当作已证实的事实。

### 普通用户看得到、关得掉吗

两套东西只在运营商的超级管理员账号下列出，这个密码不告诉用户。就算用超管账号关掉开关，联通的运维通道也会重新配置，任子行的服务器也会重新下发安装。

局限也要说清楚：只有一台设备、一个固件版本，而且分析时插件已被机主停用。评论区另一位网友在联通定制路由器 VS010 上也找到了 CuInform，而且处于运行状态。

---

## 🟥 电信：同一套插件，而且多一个内核模块

![电信光猫文章页首](images/07-telecom-bufanche-article-top.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车电信光猫图文](https://bufanche.com/guides/ct-modem-m01-plugin/)，更新于 2026 年 11 月 19 日。对应视频为第 159 期。*

![电信插件藏在哪，以及内核模块 m01-b01.ko](images/08-telecom-plugin-location-kernel-module.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：同一篇文章「这个插件藏在哪」一节。*

- 天翼网关 3.0 开始，光猫里还有一个电信改造的 OpenWrt 容器，插件装在里面。这些插件在光猫网页后台看不到，也没有开关。
- 插件真正的业务代码加密存放，启动后解密进内存，随即从硬盘删除，所以过去几年网上一直停在「疑似上报 MAC」。
- 同目录有内核模块 `m01-b01.ko`，逐包解析 HTTP、HTTPS 的域名、DNS 和 DHCP。**这是电信和这台联通光猫的一个区别：联通那台没有这个内核模块。**
- 两台电信光猫厂商、芯片、省份都不同，跑的是同一套插件，连的是同一批服务器。

![电信插件默认开启的模块：从 HTTP 里抓手机号，上报绑定实名宽带](images/09-telecom-default-http-identity.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：同一篇文章「默认开着的模块：从 HTTP 里抓手机号」「每条上报都绑着实名宽带」两节。*

**和联通的相似点：**

- 默认开启的模块从明文 HTTP 的网址、来源页、Cookie 里抓手机号、IMEI、IMSI、经纬度、手机型号等，每 30 分钟上报一次。
- 每条上报带光猫序列号和宽带注册码 LOID，对应一个实名宽带账户。
- 远程执行命令、扫内网、网页跳转、上传原始数据包、替换自身代码等开关，大部分默认关闭，由服务器下发配置打开。原帖作者的话是：你的光猫今天做什么，取决于电信服务器今天给它发什么。

**和联通的不同点：**

- 电信的上报先压缩再加密。
- 电信这篇公开分析里，没有写出联通那种 743 条按网站提取账号和搜索词的规则清单。
- 上海版插件里还有一个默认关闭的模块，从几个财经网站的网址里取股票代码。

**任子行：** 电信这边只有早期线索。2021 年有用户发现天翼网关后台有一个「公安溯源」页面，可选的溯源平台包括任子行；2023 年也有网友称在光猫固件里发现任子行 RZX 插件，但那条没有写清运营商。这些都不是和联通这篇同等级的解密证据，所以本文只写「有早期线索」。

---

## 🟩 移动：有采集，但是另一套「软探针」

![移动光猫文章页首](images/10-mobile-bufanche-article-top.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车移动光猫图文](https://bufanche.com/guides/cmcc-modem-softprobe/)，更新于 2026 年 11 月 15 日。对应视频为第 156 期。*

移动光猫里的插件，移动自己叫「软探针」，安装包名 `com.chinamobile.smartgateway.cmccdpi`，是一个 Java OSGi 插件。不翻车查了网友公开的两份固件：一份插件版本 2.2.2（系统为 2020 年），一份 4.3.2（插件文件日期 2024 年 5 月）。

![移动软探针记录的字段](images/11-mobile-softprobe-records.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：同一篇文章「软探针记什么」一节。*

- 每条业务记录同时写：去的是哪个网站（域名）、家里哪一台设备（MAC）、几点开始、持续多久、上下行流量。
- 另有一份 DNS 记录：查的域名、问的哪个 DNS 服务器、几点问的、多久答复。
- 报告里还有周围的 Wi-Fi 邻居、整条宽带的流量、下挂设备信息。

![移动软探针用明文 HTTP 上报](images/12-mobile-softprobe-plain-http.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：同一篇文章「怎么发出去：写死的服务器、明文 http」一节。*

- 两个版本的发送地址都是 `http://`，没有 `https://`。插件里虽然带着加密模块，但两个版本都没有代码调用它们。
- 老版默认 10 分钟发一次，服务器可以改，最快 2 分钟一次。

**和电信、联通相比：**

| | 移动软探针 | 电信 / 联通插件 |
| --- | --- | --- |
| 程序类型 | Java OSGi 插件 | C 外壳加 Lua 业务代码 |
| 记录粒度 | 域名、设备 MAC、时间、流量、DNS | 除连接、DNS、域名外，还会从明文 HTTP 里提取手机号、设备标识等 |
| 上报加密 | 明文 HTTP | 加密 |
| 按网站提取账号、搜索词的规则 | 公开分析没有写到 | 联通固件里有 743 条；电信默认模块按参数名抓手机号和设备标识 |
| 远程 root 命令、扫内网等开关 | 公开分析没有写到 | 有，默认多关闭，由服务器打开 |

!!! info "移动有没有那两套？"
    目前**没有找到**移动光猫装有 m01/CuInform 同一套代码的公开证据，也**没有找到**移动光猫装有任子行审计模块的公开证据。联通那篇原始帖子把「移动的对应插件」列为尚未检查。没有找到证据，不等于证明没有；但也不能写成移动也有这两套。

![移动光猫常见问题：桥接能否关掉软探针](images/13-mobile-faq-bridge-untested.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：同一篇文章「常见问题」。关于桥接，原文是：「我们没有测，不能说桥接就关掉了。桥接模式下，家里的流量还是从光猫经过。」*

---

## 🌉 改桥接够不够

![联通分析中关于桥接不够的说明](images/06-unicom-bridge-not-enough.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车联通光猫图文](https://bufanche.com/guides/cu-modem-cuinform-plugin/)「桥接够不够：补充我们第 159 期的说法」。*

- **电信：** 第 159 期按电信原帖的说法，把改桥接写成普通人最有效的一步。之后联通这篇引用了一份电信中兴 F7005TV3 的分析：电信的内核模块在桥接模式下会剥开 PPPoE 继续解析，那台的内核里还有桥接时劫持 DNS 的代码。这份分析是私人群里分享给作者的，本文没有看到原文。
- **联通：** 这台光猫上，两套程序的抓包点都挂在局域网网桥上，桥接的数据一样经过。它没有电信那种内核模块，桥接以后光猫没有上网出口，插件采集的东西传不出去。
- **移动：** 不翻车明说没有测桥接能否关掉软探针。
- **三家共通：** 就算光猫本身不采集，拨号连接也终止在运营商机房的设备上，明文 DNS 和 HTTP 在那里照样看得见。

所以比较准确的说法是：**桥接有必要，但不够。** 它能减少光猫插手你家内网的机会，也可能让部分插件失去上传通道，但它不加密你发出去的内容。

---

## ✅ 具体解决方案

下面以联通这期列出的五条办法为主线，并按电信、移动两篇的说法补上三家的差别。

![联通篇列出的五条办法](images/14-unicom-what-you-can-do.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车联通光猫图文](https://bufanche.com/guides/cu-modem-cuinform-plugin/)「能做什么」。*

### 1. 桥接＋自己的路由器拨号：必要，但不够

- 改成桥接后，光猫只负责光电转换，拨号交给你自己的路由器。
- 怎么改：联系运营商客服或装维师傅。客服电话：电信 **10000**、联通 **10010**、移动 **10086**。改之前先问清楚宽带账号和密码，自己的路由器拨号要用。
- 家里有 IPTV 电视盒子的，电信篇提醒改桥接后要在路由器上做 VLAN 绑定，否则可能看不了电视。
- 效果要分运营商看：联通这台桥接后插件传不出去；电信有分析称内核模块在桥接下仍会解析；移动没有测。所以桥接之后，下面第 3、4 条仍然要做。
- 改不了桥接的话，退一步是在光猫后面接自己的路由器。光猫看到的设备只剩这一台路由器，分不清是哪台手机；但网址、Cookie 和 HTTPS 域名照样经过它，这一招只管一半。

### 2. 关闭 TR-069 远程管理通道

- 联通篇的说法是：TR-069 是运营商远程管理和插件控制最稳的上行。
- 能不能关、关了会不会影响装维或 IPTV，各地各型号不一样。部分运营商会通过远程管理重新下发配置，普通用户未必能在后台改。动手前先问清楚，不要照着来路不明的教程操作。

### 3. DNS 加密，或者让流量走加密通道

- 每台设备使用 DoH/DoT 加密 DNS；或者让流量都走加密通道，比如翻墙软件打开 [TUN 模式](https://bufanche.com/guides/tun-mode-vs-system-proxy/)，让 DNS 查询也进入加密通道。
- 开好以后，用 [DNS 泄漏检测](https://bufanche.com/tools/dns-leak/)测一下，确认查询没有再以明文发出去。
- 开着加密通道时，光猫最多看到某台设备连了某个服务器，看不到里面访问了什么。
- 没开翻墙软件时，移动篇建议安卓手机在系统设置里把「私人 DNS」设为支持加密的公共 DNS。原文也说明，网站地址在建立连接时仍会露出一部分，这一招只管一半。

### 4. 尽量只用 HTTPS，把明文 HTTP 当成公开的

- 联通那 743 条规则、电信默认开启的身份提取模块，吃的都是明文 HTTP。走 HTTPS 时，光猫一般只能看到域名。
- 浏览器可以打开「始终使用 HTTPS」之类的选项。手机 App 和广告组件在后台发出的明文请求，屏幕上看不见，更难避免，所以前几条更重要。

### 5. 书面要求运营商说明处理了你哪些个人信息

- 联通篇和电信篇都提到，帖子作者建议依据《个人信息保护法》第 45 条，书面要求运营商告知处理了你哪些个人信息。
- 核对法条原文：[第 45 条](https://www.cac.gov.cn/2021-08/20/c_1631050028355286.htm)写的是个人有权向个人信息处理者**查阅、复制**其个人信息；「知情权」写在第 44 条。提出请求时可以同时引用这两条。运营商会不会答复、答复到什么程度，本文没有实例可以参考。

### 不建议做的事

三篇原文都写了：网上有用 root、telnet 进光猫停用或删除插件的教程，它们不教，本文也不教。光猫是运营商的设备，服务器会重新下发插件，弄坏了还要去营业厅更换，也可能影响合约和售后。

![电信篇列出的办法](images/15-telecom-what-you-can-do.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车电信光猫图文](https://bufanche.com/guides/ct-modem-m01-plugin/)「怎么办」。*

![移动篇列出的办法](images/16-mobile-what-you-can-do.png){ style="display:block; width:900px; max-width:100%; height:auto; margin:24px auto 8px; border-radius:10px; box-shadow:0 6px 18px rgba(0,0,0,0.16);" }

*图：[不翻车移动光猫图文](https://bufanche.com/guides/cmcc-modem-softprobe/)「能做什么」。移动篇把「开着翻墙软件，让光猫看不见」放在第一条。*

---

## ❓ 常见问题

**电信、联通、移动，哪家光猫的问题最严重？**
公开材料不足以给三家排严重程度。能说的是：电信和联通是同一套插件代码，联通那台另外还有任子行审计模块；移动的软探针记录的内容相对少一些，但用明文上报。

**我家是移动宽带，是不是就没有采集？**
不是。移动光猫的软探针会记录域名、设备 MAC、时间和 DNS 查询。只是目前没有公开证据表明它和电信、联通是同一套插件。

**光猫能看到我的聊天内容吗？**
公开分析没有这样的结论。HTTPS 加密的内容看不到，能看到的是域名；明文 HTTP 请求里的网址、Cookie、账号标识等则可能被读取。

**怎么知道我家光猫装没装、开没开？**
不翻车在移动篇里写，没有一个通用的查法，也不建议普通用户用超级管理员账号或 telnet 折腾。更实际的做法是按上面几条，让光猫看不到内容。

---

## 🧾 还没查清的

- 普通用户家里的光猫，此刻实际开启了哪些模块。
- 其他省份、其他型号是否一样。联通原帖提到，别的版本可能带内核引擎。
- 移动光猫是否存在同类插件或任子行模块。
- 电信光猫是否装有和联通同等级证据的任子行审计模块。
- 数据上报之后保存多久、谁能查看，以及任子行服务器之后的去向。
- 移动光猫改桥接后，软探针是否停止采集或上报。

---

## 📚 资料

- 联通原始分析：GitHub net4people/bbs 第 691 号帖，UjuiUjuMandan，2026-11-25（UTC），[链接](https://github.com/net4people/bbs/issues/691)
- 不翻车联通图文（2026-12-10 更新）：[联通光猫也有隐藏插件？743 条规则抓 QQ 号、手机号和搜索词](https://bufanche.com/guides/cu-modem-cuinform-plugin/)；视频第 187 期：[链接](https://www.youtube.com/watch?v=0aStXbco0l4)
- 不翻车电信图文（2026-11-19 更新）：[电信光猫在抄你的手机号？隐藏插件的源码被网友导出来了](https://bufanche.com/guides/ct-modem-m01-plugin/)；视频第 159 期：[链接](https://www.youtube.com/watch?v=82U_cTYksxE)
- 不翻车移动图文（2026-11-15 更新）：[移动光猫在记你上了哪些网站？查了 2020 和 2024 两版固件](https://bufanche.com/guides/cmcc-modem-softprobe/)；视频第 156 期：[链接](https://www.youtube.com/watch?v=2kW5wre240E)
- 《个人信息保护法》全文（国家网信办）：[链接](https://www.cac.gov.cn/2021-08/20/c_1631050028355286.htm)

---

## 🔗 相关链接

- **TG交流群：**[点击加入](https://telegram.me/+BwyeTrhg9NQ5MjVl)

---

## ⚠️ 免责声明

* 本文根据公开的逆向分析和报道整理，仅供技术交流，请遵守当地法律法规。
* 文中结论只对应公开材料中分析过的设备和固件版本，不同地区、不同型号可能不同。
* 截图为 2026 年 12 月 12 日对所列公开页面的截取，原页面之后如有更新，以原页面为准。
* 光猫属于运营商设备，改动配置或固件可能影响网络、合约和售后，请自行判断。
