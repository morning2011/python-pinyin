# u / ü / v 检索正规化排查与约定（umlaut-search-normalization）

> 场景：输入法接入需要兼容用户用键盘 `v` 输入的 `ü` 读音（如 `lv`=吕/绿、`nv`=女、`lve`=略）。
> 展示端仍使用带调拼音（如 `lǚ`、`nǚ`、`lüè`）；检索端接收的是上游已经转换过的拼音字符串（通常是无声调 ASCII 形式）。
> 有人提议把 `u`、`ü`、`v` 统一替换后共用一套索引。本文基于本仓库工作区（pypinyin **0.55.0**，分支 `task/265`，提交 `aab5e69`）的源码与内置字典做了全量清点和实测，给出结论、损失清单、可互换关系和落地约定。

## 0. 结论（TL;DR）

1. **`v` 与 `ü` 是同一个音位 /y/ 的两种记法，可以无损互换**。pypinyin 自己就是这么定义的：无声调风格默认把 `ü` 序列化为 `v`（`pypinyin/phonetic_symbol.py:34-38`、`pypinyin/style/_tone_convert.py:577-581`），`v_to_u=True` / `V2UMixin` 再把 `v` 换回 `ü`（`pypinyin/contrib/uv.py:45`）。对全部 426 个无声调音节键做清点，**只做 `v↔ü` 归一产生 0 组碰撞**。
2. **`u` 是另一个音位 /u/，不能并入同一类**。在声母 `n`、`l` 之后，`u` 与 `ü` 是《汉语拼音方案》里明确保留两点的最小对立：`nu`(努/怒) vs `nv`(女)、`lu`(路/鲁) vs `lv`(吕/律/绿)。把三者全局折叠后，全字典 426 个规范键中**恰好产生 2 组、也是仅有的 2 组合法音节合并**：`{lu, lv}` 与 `{nu, nv}`。这不是记号统一，而是把 /u/ 与 /y/ 两个读音身份合并，直接破坏键盘 `v` 输入存在的意义。
3. **在 `j/q/x/y`（含零声母 `yu` 系列）之后，表面拼写的 `u` 按方案就是省略了两点的 `ü`**（`ju/qu/xu/yu`、`jue/que/xue/yue`、`juan/quan/xuan/yuan`、`jun/qun/xun/yun`）。这是**带语境、可规则还原**的等价关系，pypinyin 在韵母风格 `strict=True` 下已经实现（`pypinyin/standard.py:19-30, 67-124`）；但字符级全局替换没有语境，且不能外推到 `jiu/qiu/xiu/you`（那里的 `u` 属于 `iou` 韵）。
4. **展示与检索必须使用不同约定、且由不同管线产出**：展示端用 pypinyin 默认 `Style.TONE` 从**原始汉字文本**经分词/词库生成带调拼写；检索端使用固定的无调规范键（建议直接沿用 pypinyin `Style.NORMAL` 默认的 **`v` 约定**，与键盘击键同形），查询侧只做 `v↔ü` 及带调/数字形态的无损归一。
5. **无调检索键不能恢复展示拼写**。426 个无调键中有 **397 个对应多个不同带调读音**；`lv` 一个键就对应 `lǘ/lǚ/lǜ` 三种声调、上百个汉字。声调、调位、具体字形、分词与多音语境在生成无调键时已经丢失，展示拼写只能来自原文重新转换或随文档存储的带调数据。

---

## 1. 排查方法与数据口径

- 静态阅读核心管线：字典数据、符号映射、风格转换、`standard.py` 的正词法还原、`contrib/uv.py`。
- 用仓库自带数据与库函数做全量实测（分析脚本放在仓库外 `/tmp/umlaut_audit/`，未改动项目代码）：
  - 直接读取 `pypinyin/pinyin_dict.json`（41,923 个汉字码位条目，值为逗号分隔的 **TONE 带调表面拼写**）；
  - 用 `pypinyin.contrib.tone_convert.tone_to_normal` 把每个原始读音归一成库默认的 `Style.NORMAL`（`v` 约定）键；
  - 对候选折叠函数做分组碰撞统计；
  - 对一个参考归一函数做全量变体验证。
- 测试基线：`tests/test_pinyin.py`、`tests/test_standard.py`、`tests/contrib/` 合计 **985 项通过、2 项跳过**；用 `-s` 关闭输出捕获运行整个 `tests/` 为 **1025 项通过、2 项跳过**；`pypinyin/style/_tone_convert.py`、`pypinyin/contrib/uv.py`、`pypinyin/core.py` 的文档 doctest 共 21 项全部通过。本环境系统 Python 未装 pytest-cov，运行时用 `-o addopts=...` 覆盖了 `pytest.ini` 中带 `--cov-report` 的默认 addopts；曾在不带 `-s` 的覆盖运行中看到 `tests/test_cmd.py` 10 项因 pytest 捕获 stdin 报 `OSError: reading from stdin while output is captured`，加 `-s` 后全部消失，与 u/ü/v 无关。

> 说明：`pinyin-data/`、`phrase-pinyin-data/` 是 git 子模块（当前未检出内容），分析以仓库内已生成的 `pypinyin/pinyin_dict.json` 与 `pypinyin/phrases_dict.json`（47,111 条词语）为准，这也是运行时实际加载的数据。

---

## 2. python-pinyin 中 `u / ü / v` 的事实模型

### 2.1 三层表示，不要混为一谈

| 层次 | 载体 | `ü` 的写法 | 例子（女/吕/略/居） |
|---|---|---|---|
| 字典层（权威读音） | `pypinyin/pinyin_dict.json`、`phrases_dict.json` | Unicode 带调字符或 plain `ü`；**不出现 ASCII `v`** | 女 `nǚ`、吕 `lǚ`、略 `lüè`、居 `jū` |
| 符号映射层 | `pypinyin/phonetic_symbol.py:34-38` | `ü→v`，`ǖ→v1`、`ǘ→v2`、`ǚ→v3`、`ǜ→v4` | 见下 |
| 风格输出层 | `pypinyin/style/*`、`pypinyin/contrib/*` | 按风格决定保留带调 `ü` 族还是序列化为 `v` | 见 2.3 |

`phonetic_symbol.py` 中的关键映射（`pypinyin/phonetic_symbol.py:28-38`）：

```python
"ū": "u1", "ú": "u2", "ǔ": "u3", "ù": "u4",   # /u/ 带调
# üe
"ü": "v",                                       # 不带调的 ü
"ǖ": "v1", "ǘ": "v2", "ǚ": "v3", "ǜ": "v4",    # /y/ 带调
```

即：**在 pypinyin 的 ASCII 拼音约定里，`v` 是 `ü` 的专属替身**。普通话拼音字母表中没有 `v` 这个音位，库的任何拼音输出里出现 `v` 都只可能表示 ü（`RE_TONE2` 同时把 `v` 和 `ü` 列为声调承载字符，`pypinyin/style/_constants.py:91`）。

Unicode 码位也印证二者是不同元音：

| 字符 | 码位 | 含义 | NFKD 分解 |
|---|---|---|---|
| `u` | U+0075 | /u/ | `u` |
| `ü` | U+00FC | /y/（无调） | `u + U+0308` |
| `ǚ` | U+01DA | /y/ 上声 | `u + U+0308 + U+030C` |
| `ǔ` | U+01D4 | /u/ 上声 | `U+0075`(u) + `U+030C`（组合抑扬符） |
| `v` | U+0076 | 键盘替写，非音位 | `v` |

注意 `ǚ` 与 `ǔ` 是不同的预组合字符；很多"正规化"流程（NFKD 后删除组合符、`unidecode`、朴素 `.replace('ü','u')`）会把 `ǚ` 直接抹成 `u`，这正是把 /y/ 并入 /u/ 的一条常见路径（实测：`lǚ→lu`、`nǚ→nu`、`lüè→lue`）。

### 2.2 字典数据的两个关键事实（全量清点）

对 `pinyin_dict.json` 的 1,549 个不同原始带调读音统计：

- **含 ASCII `v` 的原始读音：0 个**。字典从不以 `v` 存储读音。
- **显式含 ü 族字符（`ü/ǖ/ǘ/ǚ/ǜ`）的原始读音只有 9 个**，且全部集中在 `n/l` 声母：

  ```text
  lüè(略/率/掠…)  lüě(掠)  lǘ(驴/闾/楼异读…)  lǚ(吕/旅/履/缕…)  lǜ(律/绿/虑/氯…)
  nüè(虐/疟)      nǘ(𦓕)   nǚ(女)            nǜ(女/恧/衄/絮异读…)
  ```

  共 209 个汉字码位至少有一个显式 ü 族读音。
- 其余 ü 音（`ju/qu/xu/yu` 及其复韵）在字典里一律按**官方表面拼写**存为带调 `u`（如 居 `jū`、学 `xué`、元 `yuán`、群 `qún`、鱼 `yú`）。"这个 `u` 其实是 ü"只能靠正词法规则恢复，库把规则放在 `pypinyin/standard.py`，且**只在声母/韵母风格（`Style.FINALS*`、`strict=True`）路径调用**（`pypinyin/style/_utils.py:33-65` → `convert_finals`）。

### 2.3 同一些字在各风格下的实际输出（本仓库实测）

| 汉字（读音身份） | `Style.TONE`（默认展示） | `Style.NORMAL`（检索键候选） | `NORMAL, v_to_u=True` | `TONE2` | `TONE3` | `FINALS`(strict) | `FINALS_TONE` |
|---|---|---|---|---|---|---|---|
| 女 nǚ (/ny˨˩˦/) | `nǚ` | `nv` | `nü` | `nv3` | `nv3` | `v` | `ǚ` |
| 吕 lǚ / 旅 lǚ | `lǚ` | `lv` | `lü` | `lv3` | `lv3` | `v` | `ǚ` |
| 绿 lǜ | `lǜ` | `lv` | `lü` | `lv4` | `lv4` | `v` | `ǜ` |
| 略 lüè | `lüè` | `lve` | `lüe` | `lve4` | `lve4` | `ve` | `üè` |
| 虐 nüè | `nüè` | `nve` | `nüe` | `nve4` | `nve4` | `ve` | `üè` |
| 路 lù / 鲁 lǔ | `lù` / `lǔ` | `lu` | `lu`（不变） | `lu4`/`lu3` | `lu4`/`lu3` | `u` | `ù`/`ǔ` |
| 努 nǔ / 怒 nù | `nǔ` / `nù` | `nu` | `nu`（不变） | `nu3`/`nu4` | `nu3`/`nu4` | `u` | `ǔ`/`ù` |
| 居 jū（=j+ü） | `jū` | `ju` | `ju`（无 v 可换） | `ju1` | `ju1` | `v` | `ǖ` |
| 学 xué（=x+üe） | `xué` | `xue` | `xue` | `xue2` | `xue2` | `ve` | `üé` |
| 约 yuē（=y+üe） | `yuē` | `yue` | `yue` | `yue4` | `yue4` | `ve` | `üè` |
| 元 yuán（=y+üan） | `yuán` | `yuan` | `yuan` | `yua2n` | `yuan2` | `van` | `üán` |
| 群 qún（=q+ün） | `qún` | `qun` | `qun` | `qu2n` | `qun2` | `vn` | `ǘn` |
| 鱼 yú（=y+ü） | `yú` | `yu` | `yu` | `yu2` | `yu2` | `v` | `ǘ` |
| 酒 jiǔ（j+iou） | `jiǔ` | `jiu` | `jiu` | `jiu3` | `jiu3` | `iou` | `ioǔ` |

这些输出由以下代码约定保证：

- `lazy_pinyin` 默认 `style=Style.NORMAL`、`v_to_u=False`（`pypinyin/core.py:329-330`）；模块级 `pinyin(..., v_to_u=False)` 走 `UltimateConverter`（`pypinyin/core.py:226-282`、`pypinyin/converter.py:346-373`）。
- 无调转换最终经 `_fix_v_u`：`v_to_u=False` 时把结果里的 `ü` 全部替换成 `v`；`True` 时把 `v` 换成 `ü`（`pypinyin/style/_tone_convert.py:577-581`）。
- `V2UMixin.post_convert_style` 对最终风格结果做 `converted_pinyin.replace('v', 'ü')`（`pypinyin/contrib/uv.py:37-45`），官方测试锁定 `lazy_pinyin('战略') == ['zhan', 'lve']` 与 `v_to_u=True` 得到 `['zhan', 'lüe']`（`tests/contrib/test_uv.py:17-23`）。
- 文档明确声明该约定（`docs/usage.rst:42`、`README.rst:77`），并复述方案规则（`docs/usage.rst:194-205`）。

### 2.4 正词法的两套语境（决定"谁和谁能互换"）

《汉语拼音方案》的省点规则在库中对应 `pypinyin/standard.py`：

- **`n、l` 之后保留两点**：`nü`(女)、`lü`(吕)、`nüe`(虐)、`lüe`(略)。此时字母 `u` 单独出现就是 /u/（`nu` 努、`lu` 路），**u/ü 对立是显性的、最小对的**。
- **`j、q、x` 之后省点**：`ju/qu/xu`、`jue/que/xue`、`juan/quan/xuan`、`jun/qun/xun`，库用 `UV_RE = ^(j|q|x)(u|ū|ú|ǔ|ù)(.*)$`（`UV_MAP` 的键序）把表面 `u` 还原成 `ü`（`standard.py:19-30, 116-124`）。
- **零声母 `y` 系列**：`yu/yue/yuan/yun` 同样省点，由 `convert_zero_consonant` 处理（`standard.py:67-113`，其中 `yu→ü`、`yue→üe`、`yuan→üan`、`yun→ün`）。
- **`iou/uei/uen` 的省写**：`jiu/niu/gui/lun` 等（`standard.py:33-64, 127-161`）。这里的 `u` 不是 ü，语境还原正则只匹配声调位上的 `u/ū/ú/ǔ/ù`，不会误伤 `jiǔ`（声调在 `i` 上）。

---

## 3. "u、ü、v 统一替换共用索引"会丢掉什么

### 3.1 全量碰撞实测：折叠只产生 2 组合并，但每一组都是音位合并

把 1,549 个原始读音归一成 426 个 NORMAL-v 键后，定义提议中的等价关系 **R：`u ≡ ü ≡ v`**（无论统一到哪个目标字符，碰撞集合相同）。对每个键按"把 u/ü/v 视为同一字符类"折叠并分组：

```text
折叠前规范键：426 个（其中仅 4 个含 v：lv, lve, nv, nve）
折叠后键数：  424 个
碰撞组：      2 组（且只有这 2 组）
  FOLDED 'lu' <= ['lu', 'lv']
  FOLDED 'nu' <= ['nu', 'nv']
```

| 折叠键 | 被合并的规范键 | 各自对应的原始带调读音 | 码位规模（含 CJK 基本区） | 典型汉字 |
|---|---|---|---|---|
| `lu` | `lu` | `lu, lū, lú, lǔ, lù`（含轻声） | 303 码位 / 170 CJK | 卢芦炉鲁陆录路鹿禄… |
| `lu` | `lv` | `lǘ, lǚ, lǜ` | 145 码位 / 85 CJK | 吕侣旅履律虑绿滤氯闾驴缕… |
| `nu` | `nu` | `nu, nú, nǔ, nù` | 36 码位 / 21 CJK | 奴努弩怒帑… |
| `nu` | `nv` | `nǘ, nǚ, nǜ` | 25 码位 / 13 CJK | 女恧衄釹钕胬… |

两组碰撞的并集分别覆盖 **436** 与 **60** 个码位；同一汉字同时落在两侧（多音/异体）的有：

- `lu/lv` 重叠 12 字：`绿、録、菉、鲁、鹿、廬、盧、櫨、臚、緑、䥨、𣥐`——例如**绿**在词典中同时有 `lǜ`（绿色）与 `lù`（绿林）两个读音；
- `nu/nv` 重叠 1 字：`胬`（胬肉 `nǔ`，又有 `nǚ` 读）。

词语库（`phrases_dict.json`，47,111 条）中含 `v` 键的音节位置共 **619 处**（`lv` 334、`nv` 231、`lve` 38、`nve` 16，分布在 612 个词条）。折叠后甚至有词语自身同时包含被合并的两侧：

- `女奴` → 带调 `nǚ nú` → 规范序列 `['nv', 'nu']`，三合一折叠后变成 `['nu', 'nu']`，两个不同音节在同一个词键里同形；
- `露红烟绿` → `lù hóng yān lǜ` → `['lu','hong','yan','lv']`，折叠后首尾两个音节都成 `lu`。

`lve/nve` 折叠后得到 `lue/nue`——这两个字符串在 426 个合法键中**根本不存在**（标准音节里没有 `lue`/`nue`，`l+üe`、`n+üe` 必须带两点或以 `v` 代），即折叠还会制造伪音节键。

> 为什么"只有 2 组碰撞"仍然不可接受：索引正规化的正确性标准不是碰撞组数，而是**不得把不同读音身份映射到同一检索键**。这两组恰好覆盖普通话中 u/ü 唯一显性对立的全部最小对，也恰好是键盘 `v` 输入的目标（用户打 `lv`/`nv` 就是为了打出 `lü`/`nü` 而不是 `lu`/`nu`）。合并后，搜 `lv`（吕/绿）会召回所有 `lu`（路/鲁）文档，反之亦然；IME 接入承诺的"用 v 输入读音"在索引层被悄悄改写成另一个音。

### 3.2 对照：只统一 `v ↔ ü` 是零损失的

把规范键做 `v→ü`（或 `ü→v`）后重新分组：**碰撞组 = 0**。这与库的设计一致：在 pypinyin 输出契约内 `v` 与 `ü` 是同一音位的记号对偶，映射是双射（声调数字形态 `v1..v4` ↔ `ǖ..ǜ` 也由 `phonetic_symbol` 表保证）。实测中，对全部 426 个键的 **4,167 个拼写变体**（无调键本身、`ü` 形、每个键背后的全部原始带调读音、以及它们的 TONE2/TONE3 渲染）跑参考归一函数，结果与库的 NORMAL 键 **100% 一致，0 失败**。

### 3.3 正规化过程中具体丢失/被破坏的信息清单

1. **音位对立 /u/ vs /y/（最严重，不可逆）**
   字符级折叠把 `n/l` 后的 `u` 与 `ü/v` 等同，丢失了区别意义的元音身份。典型最小对：

   ```text
   nu  奴 nú / 努 nǔ / 怒 nù        vs  nv  女 nǚ / 衄 nǜ
   lu  卢 lú / 鲁 lǔ / 路 lù        vs  lv  吕 lǚ / 律 lǜ / 绿 lǜ
   ```

   一旦折叠落库，检索侧无法再判断一个 `lu` 键来自 `/lu/` 还是 `/ly/`。

2. **声调与调位信息（无调键本就不含，且无法从键恢复）**
   426 个 NORMAL 键中 **397 个**对应多于一个原始带调读音（全部四声+轻声的塌缩）。`lv → [lǘ, lǚ, lǜ]`、`lu → [lu, lū, lú, lǔ, lù]`。若正规化还涉及去数字/去调号，TONE2 中声调标在韵腹后（`lve4`、`yua2n`）与 TONE3 标在音节末尾（`lve4`、`yuan2`）的位置差异也会被抹平——应直接用库的 `to_normal`/`tone_to_normal`，不要手写删数字。

3. **同一汉字的多音/异读身份**
   字典中有 45 个汉字同时拥有 v/ü 类读音和含 `u` 的其他读音（启发式统计，含跨韵情况），与碰撞直接相关的常见字包括：

   | 字 | 字典读音（TONE） | NORMAL 键 |
   |---|---|---|
   | 绿 | `lǜ, lù` | `lv, lu` |
   | 女 | `nǚ, nǜ, rǔ` | `nv, nv, ru` |
   | 鲁 | `lǔ, lǚ` | `lu, lv` |
   | 鹿 | `lù, lǘ` | `lu, lv` |
   | 胬 | `nǔ, nǚ` | `nu, nv` |
   | 率 | `lǜ, shuài, lüè` | `lv, shuai, lve` |
   | 捋 | `lǚ, luō` | `lv, luo` |
   | 絮 | `xù, chù, nǜ, nà` | `xu, chu, nv, na` |
   | 録/菉/緑 | `lù, lǜ` | `lu, lv` |

   折叠后这些字的不同读音进入同一键；而真实读音由分词和词语语境决定（pypinyin 的短语库 + mmseg 分词正是为此存在）。检索键不应承担读音主键职责。

4. **正词法的语境结构**
   全局 `u↔ü↔v` 替换不区分位置：它既不能表达"`j/q/x/y` 后的 `u` 是 ü"这条规则（若统一目标是 v，会把官方键 `ju` 改成非官方的 `jv` 类串），也会把 `n/l` 后真正的 `u` 错误地当成 ü。规则是**声母条件**的，必须按音节结构处理（库的 `standard.py` 就是按 `^(j|q|x)` / 首字符 `y/w` 写的正则）。

5. **Unicode 规范化造成的隐性损失**
   若"转换过的拼音字符串"经过 NFKD + 组合符剥离或通用 transliteration，`ǚ/ǜ/ǖ/ǘ` 与 `ü` 会先于索引正规化被抹成 `u`（见 2.1 实测）。此时三合一索引只是在**已经丢失信息的输入**上再确认一次合并，问题发生在上游契约，不在索引代码。

6. **字符串的约定来源信息**
   检索端收到的串可能是：pypinyin 默认 NORMAL-v（`lv`）、`v_to_u=True` 的 NORMAL-ü（`lü`）、TONE2/TONE3 数字形（`lv3`）、TONE 带调（`lǚ`）、IME 原始击键（`lv`，部分 IME 还可能给 `jv/qv` 类形态）、或第三方有损转换（`lu`）。没有风格/来源约定时，字面相同的 `lu` 语义不同。

7. **（若索引粒度是韵母）韵母层面的同类合并**
   `_FINALS` 表中 `u` 与 `ü`、`uan` 与 `üan`、`ue`(表面) 与 `üe` 是不同韵母（`pypinyin/style/_constants.py:35-74`）。全音节键因带声母，`duan`(u an) 与 `juan`(üan) 不会撞；但如果检索在 `Style.FINALS` 产物或韵母 token 上做归一，折叠会额外合并这些韵母身份。

### 3.4 对"共用一套索引"提议的判定

- 若"统一替换"指 **`v` 与 `ü` 记号对齐**（含带调/数字形态归一）后共用索引：**可行且推荐**，这是无损的记号标准化。
- 若指 **`u`、`ü`、`v` 三者按同一字符类折叠**：**不可接受**。它在本字典上精确合并 `lu/lv`、`nu/nv` 两组对立音节（并在有损上游下波及更多带调形态），把键盘兼容变成读音身份篡改。
- 正确的"一套索引"是：**一套规范键 + 一个确定性归一函数 + 按用途分离的展示数据**，而不是把三种字符抹成一个。

---

## 4. 不同输出用途应采用的约定

| 用途 | 应采用的字符串/风格 | 由谁、从什么数据生成 | u/ü/v 约定 | 可逆性边界 |
|---|---|---|---|---|
| **展示端**（UI 拼音、候选词注音、学习卡片） | pypinyin 默认 `Style.TONE` 带调拼写：`nǚ`、`lǚ`、`lüè`、`jū`、`xué` | 对**原始汉字文本**调用 `pypinyin/lazy_pinyin(..., style=Style.TONE)`，依赖分词与 `phrases_dict` 选音；或读取文档中随存的 TONE 字段 | 严格按方案：n/l 保留 `ü` 两点与调号；j/q/x/y、y 系列用表面 `u`（显示 `jū` 而不是 `jǖ`） | 带调串在音节层面可经 `tone_convert.to_tone` 往返；但具体汉字/词语仍来自原文 |
| 展示端（仅当产品明确要"无声调但用 ü 字形"） | `lazy_pinyin(text, style=Style.NORMAL, v_to_u=True)` → `nü`、`lüe` | 同上 | `ü` 约定；这是展示变体，不是检索键 | 仍无声调 |
| **检索索引键（文档侧）** | `Style.NORMAL` 默认 **v 约定**的逐音节 token：`nv`、`lv`、`lve`、`nve`、`ju`、`xue`、`yuan` | 上游转换服务用 pypinyin 生成后，在写入前过统一归一函数（第 6 节） | `v` 唯一代表 ü；`u` 永远是 /u/；j/q/x/y 保持官方表面 `u` | 有损键，不用于恢复展示 |
| **检索查询键（IME/用户侧）** | IME 击键拼音或上游已转换串，逐音节过同一归一函数 | 接入层 | 接受 `v`、`ü`、带调/数字形态；可选接受 `jv/qv/...` 语境变体 | 归一后与索引键同空间 |
| **内部权威读音/日志/调试** | 保留 `Style.TONE`（或 TONE3 数字串） | pypinyin 转换结果原样留存 | Unicode 带调 | 音节级可逆，建议作为文档冗余字段 |
| 多音节/词语检索 | 逐音节 token 序列（如 `['nv','er']`、`['lv','se']`），不要把整串当一个键 | 与 pypinyin 逐字输出对齐 | 每个 token 独立归一 | 序列还携带分词/词边界信息 |

契约要点：

- **转换生产方与索引方必须约定风格标签**。最省事的契约：转换服务输出 pypinyin `lazy_pinyin` 默认 NORMAL（v 形）；若输出 `v_to_u=True` 的 ü 形或 TONE2/TONE3，检索归一函数必须能识别（第 6 节函数已覆盖这些形态）。
- **展示链路不得依赖检索键反推**。命中检索后返回文档 ID/原文汉字，展示端对原文重新跑 pypinyin TONE（这样 `绿色→lǜ sè`、`绿林→lù lín` 这类语境多音才能正确）；若展示性能敏感，可在索引文档里冗余存储生成时的 TONE 数组，但要随词库/分词版本更新。
- 不要用 `strict=False` 或 `Style.FINALS` 产物做全音节检索键：`strict` 只影响声母/韵母风格（`docs/usage.rst:194-195`），FINALS 会丢掉声母并把 ü 还原成底层韵母（`女→v`、`居→v`），那是另一种索引粒度。

---

## 5. 拼写关系：哪些可以互换，哪些会合并不同音节

### 5.1 无损等价关系（同一读音身份，允许归一）

| 关系 | 例子 | 依据 |
|---|---|---|
| `v ⇄ ü`（ASCII 替身 ↔ 标准字母） | `lv ≡ lü`、`nv ≡ nü`、`lve ≡ lüe`、`nve ≡ nüe` | `phonetic_symbol.py:34`、`_fix_v_u`、`V2UMixin` |
| 带调 `ü` 族 ↔ v+数字（TONE2/TONE3） | `lǚ ≡ lv3`；`lǜ ≡ lv4`；`lüè ≡ lve4`；`nǚ ≡ nv3`；`ǖ ≡ v1` | `phonetic_symbol.py:35-38`、`style/tone.py`、`_tone_convert.py` |
| 带调 `u` 族 ↔ u+数字 | `lǔ ≡ lu3`、`lù ≡ lu4`、`jū ≡ ju1` | `phonetic_symbol.py:28-31` |
| IME 键盘击键 `v` ↔ 标准 ü 拼写 | 用户打 `lv` 期望 `lü`（吕/旅/律/绿…），打 `nv` 期望 `nü`（女…） | 通用输入法约定 + 本库默认 v 键正好同形 |
| TONE2 数字位 ↔ TONE3 数字位 | `yua2n ≡ yuan2`、`zho1ng ≡ zhong1` | `RE_TONE3` 移位规则；用库转换，勿手写 |

### 5.2 语境条件等价（仅在 j/q/x/y / y 零声母后；建议作为查询侧可选别名）

以下串中 `v` 占据的是"被省点的 ü"位置，与官方表面 `u` 拼写指同一音节；归一到 pypinyin 的官方键：

```text
jv→ju   qv→qu   xv→xu   yv→yu
jve→jue qve→que xve→xue yve→yue
jvan→juan qvan→quan xvan→xuan yvan→yuan
jvn→jun qvn→qun xvn→xun yvn→yun
jǖ→ju（带调形态经 to_normal 先变 jv 再走语境规则）
```

已对全部 16 个音节逐一构造 `v` 变体并验证归一后回到规范键（0 失败）。注意三点：

- 这是**声母条件规则**，正则只匹配串首 `(j|q|x|y)v`；`lv/nv/lve/nve` 不匹配，保持 v（它们在规范键里本来就用 v）。
- **不得外推到 `jiu/qiu/xiu/you`**：其中的 `u` 是 `iou` 韵的组成部分（酒/秋/休/优），`jiv` 之类不是合法拼音，归一函数对它原样保留（落入"未知键"而非错误合并）。
- 归一目标是**官方表面拼写** `ju/qu/xu/yu`；展示端同样必须显示 `jū` 而非 `jǖ`（方案要求省点），即这条等价只服务检索匹配，不改变展示约定。

### 5.3 禁止的替换（会把不同合法音节合并）

| 禁止的折叠 | 合并的身份 | 后果 |
|---|---|---|
| `v→u` 或 `ü→u`（或三者归并） | `lv/lü`(/ly/) 与 `lu`(/lu/) | 吕/律/绿(lǜ) 与 路/鲁/鹿 互串召回 |
| 同上，`nv/nü` 与 `nu` | `nv`(/ny/) 与 `nu`(/nu/) | 女 与 努/怒/奴 互串召回 |
| `u→v` / `u→ü` 全局替换 | 同样合并上述两对（方向不同、等价类相同） | 把真 /u/ 音节改写成 ü 键 |
| 对带调串直接按 ASCII 字符替换而不先做声调归一 | `lǚ`(ü+上声) 与 `lǔ`(u+上声) 等预组合字符不被命中，归一不一致 | 索引/查询空间分裂，部分形态漏匹配 |
| 把 j/q/x/y 后的规则用于所有声母 | 可能伪造/错并音节 | 破坏 n/l 对立与 iou 收缩 |
| 在无调键上声称可反推带调展示 | `lv` → 无法确定 `lǘ/lǚ/lǜ` | 展示张冠李戴（如把"绿 lǜ"显示成"闾 lǘ"的调） |

### 5.4 上游已经有损（ü 被转成 u）时怎么办

如果检索端收到的 `lu/nu` 实际来自 NFKD+去符号或第三方 `ü→u` 转换，**信息在进入检索系统前已经丢失**，任何索引内归一都无法还原。按优先级：

1. **修生产端契约（推荐）**：转换服务改用 pypinyin `Style.NORMAL` 默认 v 形，或显式 `v_to_u=True` 的 ü 形，并在接口文档写明风格；从源头保留对立。
2. **遗留有损通道做显式歧义扩展**：对该通道的 `lu` 同时查规范键 `lu` 与 `lv`、`nu` 同时查 `nu` 与 `nv`；命中结果携带"匹配自哪个规范音节"的标记，用词语库、分词、频次/上下文排序，并在必要时让用户确认。**不要**把两组键物理合并成一个索引键后宣称无歧义。
3. IME 原始击键（通常仍含 `v`）走第 6 节无损归一即可，不属于有损通道。

---

## 6. 推荐落地设计

### 6.1 统一检索规范键（canonical search key）

**规范**：每个音节 token 归一为 pypinyin `Style.NORMAL` 默认的 v 约定字符串（小写、无声调、`v` 代表 ü、`u` 代表 /u/）。这套键与键盘 `v` 击键同形，且是仓库默认行为与测试锁定的约定。

参考实现（已用全字典 4,167 变体 + 16 个语境变体验证；依赖项目已有的 pypinyin）：

```python
import re
from pypinyin.contrib.tone_convert import to_normal

# 仅处理 j/q/x/y 之后用 v 写 ü 的非官方击键形态。
# 注意：不能写成全局 u/ü/v 互替；n/l 后的 v 必须保留。
_JQXY_V_PREFIX = re.compile(r'^(j|q|x|y)v')

def canonical_pinyin_key(syllable: str) -> str:
    """把任意来源的【单个音节】拼音串归一为检索规范键。

    归一空间 = pypinyin Style.NORMAL(v 约定)：
        女 nǚ / nv / nü / nv3  -> 'nv'
        吕 lǚ / lv / lü / lv3  -> 'lv'
        略 lüè / lve / lüe / lve4 -> 'lve'
        路 lù / lu / lu4       -> 'lu'   # 保持与 'lv' 不同
        居 jū / ju / jv / jǖ   -> 'ju'
        学 xué / xue2 / xve    -> 'xue'
    """
    s = (syllable or '').strip().lower()
    # TONE 带调、TONE2/TONE3 数字、以及已是 'lv'/'lü' 的无调串，
    # 都归一到无调 v 键（该函数对 'lv' 幂等，且不会动普通 u）。
    s = to_normal(s)
    # 兼容 IME/键盘在 j/q/x/y 后用 v 表示省点 ü 的形态：
    # jv->ju, qve->que, xvan->xuan, yvn->yun ...
    s = _JQXY_V_PREFIX.sub(r'\1u', s)
    return s

def canonical_pinyin_tokens(pinyin_str_or_list):
    """多音节输入：按 token 分别归一。

    传入 pypinyin lazy_pinyin 的 list 时逐元素处理；
    传入空格分隔字符串时先 split（IME 也可按自己的音节切分器传入 list）。
    """
    if isinstance(pinyin_str_or_list, str):
        tokens = pinyin_str_or_list.split()
    else:
        tokens = list(pinyin_str_or_list)
    return [canonical_pinyin_key(t) for t in tokens if t]
```

若检索服务是独立进程、不便依赖 pypinyin，可在边界用一张自包含映射完成同一第一步（预组合带调字符必须在 NFKD 之前映射，否则 `ǚ` 会被拆成 `u+组合符` 而丢 ü）：`āáǎà→a`、`ēéěè→e`、`ōóǒò→o`、`īíǐì→i`、`ūúǔù→u`、`üǖǘǚǜ→v`、`ńňǹ→n`、`ḿ→m`，删除数字 `0-5`，再套用上面的 `_JQXY_V_PREFIX`；对 `m̄/m̀/ê̄/ê̌` 等罕见音节可回退调用 pypinyin 或原样保留。

### 6.2 三条管线职责分离

```text
原始汉字文本
   │
   ├─(A) 展示管线：pypinyin.pinyin(text, style=Style.TONE)
   │      分词 + phrases_dict 选音 → 带调展示串（nǚ / lǚ / lüè / jū …）
   │      结果：直接渲染 UI，或冗余存入文档 display_pinyin 字段
   │
   └─(B) 索引管线：pypinyin.lazy_pinyin(text, style=Style.NORMAL)
          → ['nv','lv', ...] → canonical_pinyin_tokens
          → 倒排索引（建议保留 token 序列，支持短语/邻接匹配）

IME / 用户查询
   └─(C) 查询管线：IME 拼音串或上游"已转换拼音字符串"
          → 按音节切分 → canonical_pinyin_tokens
          → 与 (B) 同一键空间匹配
          → 命中文档 → 返回原文/ID → 展示走 (A)
```

索引侧（如 Elasticsearch/OpenSearch 或自研倒排）如果选择在分析器里做归一，对应到一个 **`ü→v` 的字符过滤 + 声调去除**（或直接在写入/查询应用层调用上面的函数）；**不要配置 `u↔v↔ü` 同义过滤器**。若希望同时支持 ü 字形规范键（团队若选 `v_to_u=True` 作为规范），只需把规范目标换成 `ü` 并把归一函数里的 `v` 映射到 `ü`，全链路保持同一个选择即可——关键是 `u` 永远不参与这个等价类。

### 6.3 建议锁定的测试契约（参数化用例）

```python
# 无损等价：同一身份的各种写法必须归一到同一键
assert canonical_pinyin_key('lv') == canonical_pinyin_key('lü') == 'lv'
assert canonical_pinyin_key('lǚ') == canonical_pinyin_key('lv3') == 'lv'
assert canonical_pinyin_key('lve') == canonical_pinyin_key('lüe') == \
       canonical_pinyin_key('lüè') == canonical_pinyin_key('lve4') == 'lve'
assert canonical_pinyin_key('nv') == canonical_pinyin_key('nü') == \
       canonical_pinyin_key('nǚ') == 'nv'
# 语境别名：j/q/x/y 后的 v 形态对齐官方表面键
assert canonical_pinyin_key('jv') == 'ju'
assert canonical_pinyin_key('qvan') == 'quan'
assert canonical_pinyin_key('yve') == 'yue'
assert canonical_pinyin_key('xvn') == 'xun'
# 身份保护：最小对立永远不得相等
assert canonical_pinyin_key('lv') != canonical_pinyin_key('lu')
assert canonical_pinyin_key('nv') != canonical_pinyin_key('nu')
assert canonical_pinyin_key('lve') != canonical_pinyin_key('lue')
assert canonical_pinyin_key('nve') != canonical_pinyin_key('nue')
# iou 收缩不得被语境规则误伤
assert canonical_pinyin_key('jiu') == 'jiu'
assert canonical_pinyin_key('you') == 'you'
# 幂等
assert canonical_pinyin_key(canonical_pinyin_key('lǜ')) == 'lv'
```

还应加一条**数据级回归**：用 `pypinyin.pinyin_dict` 全量读音生成规范键集合，断言第 3.1 节的碰撞白名单恰好只有 `{lu,lv}`、`{nu,nv}` 两组"被禁止折叠"，而 `v↔ü` 归一碰撞数为 0——防止后续有人把全局折叠加回管线。

### 6.4 与现有 pypinyin 扩展点的配合

- 若团队希望 pypinyin 直接输出 ü 形检索/展示中间串，用 `pypinyin.pinyin(..., v_to_u=True)` 或自定义 `V2UMixin` 转换器（`pypinyin/contrib/uv.py` 已有现成实现与用法文档）；但注意它只做 `v→ü`，**不会、也不应**处理 `u`。
- 若检索端收到的是用户传入的拼音而非汉字，pypinyin 没有"拼音串→汉字"的检索能力；归一函数属于接入层职责，不要尝试用 `load_single_dict(..., style='tone2')` 之类接口解析查询串（那是载入汉字读音字典用的，见 `pypinyin/core.py:19-53`）。
- 变调（`tone_sandhi`）、轻声数字（`neutral_tone_with_five`）只影响带调/数字风格输出；检索无调键不受影响，展示端如需语流变调可启用对应 mixin。

---

## 7. 关于可逆性的明确声明

- **从无调检索键不能总能恢复展示拼写**。无调键是多对一的有损投影：`lv` 可能展示为 `lǘ`（闾/驴）、`lǚ`（吕/旅/履）或 `lǜ`（律/绿/虑）；`lu` 对应五个调位与数百字。即便用 `v→ü` 还原出 `lü` 的形状，也恢复不了声调、调号位置、具体汉字，更恢复不了词语语境中的多音选择（如 `绿` 的 `lǜ/lù`、`女` 的 `nǚ/nǜ/rǔ`）。
- **带调串或 TONE2/TONE3 数字串在音节层面是可逆的**：`pypinyin.contrib.tone_convert.to_tone('lv3') == 'nǚ'` 类转换由库保证（`pypinyin/style/_tone_convert.py:49-72, 429-450`），但这只恢复"音节+声调"，不恢复字与词。
- 因此系统的正确分工是：**检索键负责召回（保留 u/ü 对立即可，不承担展示）；展示拼写由原始汉字经 pypinyin 带调管线生成或从文档冗余字段读取**。任何设计文档、接口注释和用户提示都不应声称"检索键可还原带调拼音"。

---

## 8. 验证记录摘要

| 验证项 | 结果 |
|---|---|
| 字典码位条目 / 原始带调读音 / NORMAL-v 键 | 41,923 / 1,549 / 426 |
| 原始读音中含 ASCII `v` | 0 |
| 显式 ü 族原始读音 | 9 个，全在 n/l 语境 |
| NORMAL 键中含 `v` | 仅 `lv, lve, nv, nve` |
| 三合一 `u≡ü≡v` 折叠碰撞组 | 2 组：`{lu,lv}`、`{nu,nv}`（426→424 键） |
| 安全 `v↔ü` 归一碰撞组 | 0 |
| 无调键对应多个带调读音的键数 | 397 / 426 |
| 碰撞键码位规模 | `lu` 303 / `lv` 145（重叠 12）；`nu` 36 / `nv` 25（重叠 1） |
| 短语库含 v 音节位置 | 619 处 / 612 词条；含双侧碰撞的词：`女奴`、`露红烟绿` |
| 参考归一函数：1,549 原始读音与库 NORMAL 键一致性 | 100%（0 不符） |
| 参考归一函数：全键 4,167 拼写变体 | 0 失败 |
| j/q/x/y 的 16 个 v 变体语境往返 | 16/16 通过 |
| 测试基线 | `tests/test_pinyin.py`、`tests/test_standard.py`、`tests/contrib/` 合计 985 通过 / 2 跳过；全量 `tests/`（`-s`）1025 通过 / 2 跳过；关键模块 doctest 21 通过 |

复现实验脚本（仓库外）：`/tmp/umlaut_audit/enumerate.py`（碰撞清点）、`/tmp/umlaut_audit/validate_canonical.py`（归一函数验证）。

---

## 附：关键代码位置索引

- `pypinyin/phonetic_symbol.py:34-38` —— `ü/ǖ/ǘ/ǚ/ǜ → v/v1/v2/v3/v4` 映射
- `pypinyin/constants.py:70-126` —— `Style` 各风格定义与别名
- `pypinyin/core.py:226-282` —— 模块级 `pinyin(..., v_to_u=False)`
- `pypinyin/core.py:329-388` —— `lazy_pinyin(..., v_to_u=False, ...)`
- `pypinyin/converter.py:306-312` —— 风格分发 `convert_style`
- `pypinyin/converter.py:334-373` —— `_v2UConverter` 与 `UltimateConverter` 的 `v_to_u` 钩子
- `pypinyin/contrib/uv.py:37-45` —— `V2UMixin`：最终结果 `v → ü`
- `pypinyin/style/_tone_convert.py:17-46` —— `to_normal`（带调/数字 → 无调 v 键）
- `pypinyin/style/_tone_convert.py:49-72` —— `to_tone`（v → ü 后还原带调）
- `pypinyin/style/_tone_convert.py:571-581` —— `_v_to_u` / `_fix_v_u`（v/ü 约定的最终裁决）
- `pypinyin/style/_constants.py:35-74` —— `_FINALS` 韵母表（`u` 与 `ü`、`üe/üan/ün` 分立）
- `pypinyin/style/_constants.py:91-93` —— TONE2/TONE3 正则（同时含 `v`、`ü`）
- `pypinyin/style/_utils.py:33-65` —— `get_finals(strict)` 调用 `convert_finals`
- `pypinyin/standard.py:19-30` —— `UV_MAP` / `UV_RE`（j/q/x 后 u→ü）
- `pypinyin/standard.py:67-113` —— 零声母 y/w 还原（`yu→ü` 等）
- `pypinyin/standard.py:116-161` —— `convert_uv / convert_iou / convert_uei / convert_uen / convert_finals`
- `tests/contrib/test_uv.py:17-23` —— v/ü 约定的回归测试
- `docs/usage.rst:39-43, 194-212` —— 官方约定说明与 strict 正词法规则
