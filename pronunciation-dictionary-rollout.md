# 发音词典上线影响排查与迁移建议（python-pinyin）

> 场景：搜索服务允许运营调整汉字读音。存量联系人索引以**首选读音**构建主索引，
> **其余读音**进入扩展索引。新版词典上线后，业务希望新请求立即采用新的读音顺序，
> 同时要求存量索引与实时检索不发生静默分叉。
>
> 排查对象：本仓库 `pypinyin==0.55.0`（分支 `task/251`，快照提交 `aab5e69`），
> 随包数据 `pypinyin/pinyin_dict.json`（41,923 个汉字）与
> `pypinyin/phrases_dict.json`（47,111 个词条），均与 HEAD 一致。
> 文中所有行为结论均在本仓库代码上实测复现（实验见附录 A）。

---

## 1. 结论速览（先回答三个核心问题）

1. **词典更新不是"改一个排序表、所有转换一起变"。** 一次转换依次经过三个串联环节：
   **读音覆盖（候选全集与顺序）→ 词组消歧（分词 + 词库精确命中优先于单字库）→
   风格转换后的逐字位保序去重**。词典更新落在哪一层、输入被切成什么片段、
   建键使用哪种 `Style`，决定了实际改变的是主键、扩展键、候选数量，还是什么都不变。

2. **首选键与扩展键是否同时改变，取决于更新类型和命中路径，不能一概而论：**
   - **单字库纯重排 + 逐字路径**：首选键（`heteronym=False` 取的第一个音）必然换到新首位；
     多音字候选**集合不变但顺序改变**。若扩展索引按"其余读音 = 候选 `[1:]`"划分，
     则主/扩的**成员划分同时换位**——旧首选落入扩展，新首选原本在扩展里
     （实测 `解东`、`单雄信`、`区杰`、`纪岚`、`阚建军` 均如此，见 §5）。
   - **词库新增/覆盖姓名词条**：该字符串从"逐字查单字库"切换为"整词命中词库"，
     首选改为词库指定音；而内置词库词条几乎每字只有一个读音（47,111 条中仅
     `朝阳`、`那些` 2 条含多读音字位，且无单字键），**查询侧扩展候选会塌缩为空**
     （实测新增 `查良镛`、`阚建军` 词条后新扩展键为 `[[], [], []]`）。
   - **读音覆盖增删**：扩展键集合直接增减；首选键仅在新读音被置于首位或首位被删时改变。
   - **粗粒度风格（`NORMAL`/`FIRST_LETTER`/`INITIALS` 等）**：声调差异或同声母候选
     会被去重折叠，部分重排在最终键字符串上**不可见**（如 `纪` 的 `jǐ/jì` 在
     `NORMAL` 下都变成 `ji`），形成"配置改了、键没变"的假象。

3. **只更新单字库或只更新词库，都不可能保证所有姓名采用运营指定读法：**
   - 只改**单字库**：被 `PHRASES_DICT` 精确命中的片段完全不查单字库，词内读法纹丝不动
     （重排 `解` 为 `xiè` 首位后，`解释` 仍是 `jiě-shì`、`长江` 仍是 `cháng-jiāng`）；
     而且全局字序是"一刀切"，无法表达同一字在不同姓名中的个案
     （如 `朴` 作姓氏可读 `piáo`，但人名"朴树"约定读 `pǔ`）。
   - 只改**词库**：只有分词后恰好等于词条键的片段才受影响；本快照词库以通用词为主，
     `先生`、`学生`、`建议`、`电话`、`联系人`、`姓名`、`中心` 等常用串均不在库中，
     大量姓名（`沈括`、`纪岚`、`单县` 以及未收录的全名）仍逐字走单字库旧顺序。
   - 此外，**词库本身驱动分词器前缀集**，加词/改词会改变切分边界，进而改变走哪条查表路径；
     词典是进程级全局状态且库内无版本戳、无结果缓存，"新请求立即生效"与"存量索引是旧快照"
     之间不存在自动对齐机制。

**因此迁移的核心不是"上线新词典"这一个动作，而是：词典版本化 + 索引键生成契约统一 +
存量索引按版本全量重建（双索引/双读灰度 + 对账）+ 查询侧版本路由。** 具体方案见 §7。

---

## 2. 转换链路代码地图

### 2.1 两份词典的数据结构与"顺序即优先级"

| 词典 | 文件 | 结构 | 顺序语义 |
|---|---|---|---|
| 单字拼音库 `PINYIN_DICT` | `pypinyin/pinyin_dict.json`（`pypinyin/pinyin_dict.py:13-22` 启动加载，键转 `int` 码位） | `{码位: "读音1,读音2,..."}`，如 `0x89E3(解): "jiě,jiè,xiè"` | 逗号分隔列表的**第一项是默认/首选读音**，其余为多音字候选 |
| 词语拼音库 `PHRASES_DICT` | `pypinyin/phrases_dict.json`（`pypinyin/phrases_dict.py:14-20`） | `{"词语": [[字1读音...], [字2读音...], ...]}`，如 `"解数": [["xiè"], ["shù"]]` | 每个字位的内层列表第一项是该词内的首选读音；词级消歧结果直接覆盖单字库 |

运行时全局对象在 `pypinyin/constants.py:14-27` 装配：

```python
# constants.py:15-19  PYPINYIN_NO_PHRASES 可彻底禁用词库（PHRASES_DICT = {}）
if os.environ.get('PYPINYIN_NO_PHRASES'):
    PHRASES_DICT = {}
else:
    from pypinyin import phrases_dict
    PHRASES_DICT = phrases_dict.phrases_dict

PINYIN_DICT = pinyin_dict.pinyin_dict          # constants.py:22
if not os.environ.get('PYPINYIN_NO_DICT_COPY'): # constants.py:25-27
    PINYIN_DICT = PINYIN_DICT.copy()           # 默认是 JSON 原对象的副本
    PHRASES_DICT = PHRASES_DICT.copy()
```

`converter.py:8-11` 与 `core.py:9-11` 都是 `from pypinyin.constants import PINYIN_DICT, PHRASES_DICT`
**按引用绑定**这两个副本。实测确认：

- `pypinyin.constants.PINYIN_DICT is pypinyin.converter.PINYIN_DICT` → `True`
- `constants.PINYIN_DICT is pypinyin.pinyin_dict.pinyin_dict`（JSON 加载原对象）→ `False`
  （默认 copy 模式下）

这意味着：运行期热更新必须原地修改 `constants` 里的同一对象（`load_*` 正是这么做的）；
直接替换 `pypinyin_dict.pinyin_dict` 模块属性**不会**传导到转换器。

### 2.2 一次 `pinyin()` 调用的完整流水线

```
输入 hans（字符串或已分词列表）
  │  core.py:90-102  Pinyin.pinyin
  ├─ 字符串 → seg()：simpleseg.seg 先按"汉字/非汉字"切成汉字段与非汉字段
  │     pypinyin/seg/simpleseg.py:11-21
  │     汉字段 → pypinyin/seg/mmseg.seg.cut() 最大正向匹配分词
  │           pypinyin/seg/mmseg.py:18-81（严格模式 no_non_phrases=True，mmseg.py:130）
  │           前缀集 PrefixSet 由 PHRASES_DICT 全部键的所有前缀训练而成
  │           （mmseg.py:111-112；train 只增不清，mmseg.py:95-105）
  │  （若传入 list：UltimateConverter 路径下汉字元素原样作为一个片段，core.py:93-100）
  ▼
对每个分词片段 words 调用 DefaultConverter.convert()   converter.py:34-69
  │
  ├─ 整个片段是汉字 → _phrase_pinyin()              converter.py:243-262
  │     ├─ words in PHRASES_DICT：deepcopy(词库值)  ← 词库精确命中，整词覆盖，不再查单字库
  │     └─ 否则逐字 _single_pinyin()                converter.py:284-304
  │           pys = PINYIN_DICT[ord(han)].split(',')  # 该字全部读音（顺序=优先级）
  │
  ├─ post_pinyin 钩子（声调变调等，UltimateConverter，converter.py:375-387）
  │
  ├─ convert_styles()                               converter.py:264-282
  │     ├─ heteronym=True ：每个字位保留全部读音，逐个做 Style 转换
  │     └─ heteronym=False：orig_pinyin = item[0]  ← 只取词/字列表的第一个音（首选键来源）
  │
  └─ _remove_dup_and_empty(pys)                     converter.py:69 → utils.py:25-34
        对每个字位的候选列表【在风格转换之后】保序去重、去空；
        空列表兜底为 ['']
```

模块级便捷函数 `pypinyin.pinyin()` / `pypinyin.lazy_pinyin()` 每次调用新建
`UltimateConverter`（`core.py:279-280`、`core.py:384-386`），但转换器读取的是
**同一个进程级全局词典**；包内没有任何拼音结果缓存（全仓 grep 无 `lru_cache`/`cache`）。
`slug()` 使用模块级 `_default_pinyin`（`core.py:195-196, 319-325`，`DefaultConverter`），
词典查表逻辑与上面完全一致。

### 2.3 两个官方更新入口的真实语义

`pypinyin/core.py:19-53`：

```python
def load_single_dict(pinyin_dict, style='default'):
    ...
    PINYIN_DICT.update(pinyin_dict)     # core.py:31  原地整体替换"码位 → 逗号串"
    mmseg.retrain(mmseg.seg)            # core.py:33  用词库键重建前缀集（增量 add）

def load_phrases_dict(phrases_dict, style='default'):
    ...
    PHRASES_DICT.update(phrases_dict)   # core.py:51  原地更新/新增词条
    mmseg.retrain(mmseg.seg)            # core.py:53  重建前缀集
```

要点：

- `load_single_dict` 的值是**完整覆盖**该码位的逗号读音串（调用方给定顺序就是新优先级），
  不是与旧列表合并；`style='tone2'` 时先做数字声调→符号声调转换（`core.py:26-29`）。
- `load_phrases_dict` 是 **dict `update` 语义：新增或覆盖同名键，不支持删除**。
- `mmseg.retrain()` 调 `PrefixSet.train()`，而 `train` 只 `set.add` 所有前缀、
  **从不清空**（`mmseg.py:95-105, 133-140`）。实测：加载 `测试名` 后
  `'测试名' in mmseg.p_set` 为 `True`；手动 `del PHRASES_DICT['测试名']` 后前缀集仍含该键；
  严格切分因要求有效词必须 `word in PHRASES_DICT`（`mmseg.py:39`）会回退为逐字
  `['测','试','名']`，但旧前缀残留在集合中，再次 `retrain` 也不会清除。

---

## 3. 三层机制的关系：读音覆盖 × 词组消歧 × 候选去重

这三层是**串联的选择/过滤链**，共同决定最终进入索引的键：

```
① 读音覆盖（候选全集）                ② 词组消歧（选择查表路径）          ③ 候选去重（落键前收敛）
PINYIN_DICT[字] 逗号有序列表   ──┐                          ┌── 分词片段 == 词库键？
PHRASES_DICT[词] 每字有序列表  ──┴─► 分词(mmseg, 前缀集     ──┤   是 → 用词内列表（通常每字 1 音）
                                    本身由词库键训练)         └─ 否 → 逐字用 PINYIN_DICT 列表
                                                              │
                                                              ▼
                                              heteronym=False 取 [0]（主索引首选键）
                                              heteronym=True  取全部（扩展索引候选）
                                                              │
                                                              ▼
                                              按 Style 转换（带调/无声调/首字母/声母…）
                                                              │
                                                              ▼
                                              _remove_dup_and_empty：
                                              按字位、转换后、保序去重
```

- **读音覆盖决定"有哪些候选、谁是第一"**。词典列表顺序即优先级：`lazy_pinyin` /
  主索引键永远是每个字位的第 0 个原始读音（`converter.py:276`）。运营"调整顺序"本质上是
  改写这个有序列表。
- **词组消歧决定"这个字最终受哪份覆盖表管辖"**。词库精确命中时，单字库的候选**根本不被读取**
  （`converter.py:255-260` 是 if/else 两条互斥路径）。词库条目把上下文读音固化下来
  （姓氏/多音词/专名），例如本快照实测：

  | 输入 | 分词 | 首选（`lazy_pinyin` NORMAL） | `heteronym=True`（TONE） | 消歧来源 |
  |---|---|---|---|---|
  | `解东` | `解/东` | `jie-dong`（旧首选，姓氏音 `xiè` 在第 3 位） | `[jiě, jiè, xiè]` | 单字库逐字 |
  | `解数` | `解数` | `xie-shu` | `[xiè] [shù]` | 词库固化姓氏音 |
  | `姓解` | `姓解` | `xing-xie` | `[xìng] [xiè]` | 词库固化姓氏音 |
  | `单雄信` | `单/雄/信` | `dan-xiong-xin`（姓氏 `shàn` 在第 3 位） | `[dān, chán, shàn]` | 单字库逐字 |
  | `单于` | `单于` | `chan-yu` | `[chán] [yú]` | 词库（匈奴专名） |
  | `查良镛` | `查/良/镛` | `cha-liang-yong`（姓氏 `zhā` 在第 2 位） | `[chá, zhā, chái]` | 单字库逐字 |
  | `区杰` | `区/杰` | `qu-jie`（姓氏 `ōu` 在第 2 位） | `[qū, ōu]` | 单字库逐字 |
  | `尉迟恭` | `尉迟/恭` | `yu-chi-gong` | `[yù] [chí] [gōng]` | 词库复姓 `尉迟` |
  | `乐毅` | `乐毅` | `yue-yi`（单字库首选是 `lè`） | `[yuè] [yì]` | 词库人名消歧 |
  | `李长江` | `李/长江` | `li-chang-jiang` | `[lǐ] [cháng] [jiāng]` | 词库词 `长江` |
  | `纪岚` | `纪/岚` | `ji-lan`（TONE 下为 `jì-lán`，姓氏 `jǐ` 在第 2 位） | `[jì, jǐ]` | 单字库逐字 |
  | `阚建军` | `阚/建/军` | `han-jian-jun`（姓氏 `kàn` 在第 2 位，首位是 `hǎn`） | `[hǎn, kàn]` | 单字库逐字 |
  | `沈括` | `沈/括` | `shen-kuo` | `[shěn, chén, tán]` | 单字库逐字 |
  | `朴树` | `朴/树` | `pu-shu` | `[pǔ, piáo, pò, pū, pō]` | 单字库逐字（无此人名条） |
  | `什么` | `什么` | `shen-me` | `[shén] [me]` | 词库 |
  | `先生` | `先/生` | `xian-sheng` | `[xiān] [shēng]` | **词库未收录**，回退单字 |

  这张表说明：运营期望的"姓名读法"在当前数据里同时分布在三种状态——
  词库已固化（`解数`、`乐毅`、`尉迟`）、单字库列表里有但顺序靠后（`解东`、`单雄信`、
  `查良镛`、`阚建军`）、以及候选覆盖本身需要补充/个案化（`朴树` 的约定读音）。
- **最终候选去重决定"键字符串的实际形态与顺序"**。它发生在 `Style` 转换**之后**、
  按每个字位独立进行、保留首次出现顺序（`utils.py:15-34`）。实测折叠效果：

  | 字 | `Style.TONE` | `Style.NORMAL` | `Style.INITIALS` / `FIRST_LETTER` |
  |---|---|---|---|
  | `纪`（默认序 `jì,jǐ`） | `[['jì','jǐ']]` | `[['ji']]`（调差异折叠） | `[['j']]` |
  | `解`（重排后 `xiè,jiě,jiè`） | `[['xiè','jiě','jiè']]` | `[['xie','jie']]` | `[['x','j']]`（旧序为 `[['j','x']]`，**存活顺序翻转**） |
  | `的` | `[['de','dī','dí','dì']]` | `[['de','di']]` | `[['d']]` |

  含义：① 词典里的"读音覆盖数" ≠ 最终索引候选数，粗粒度键会系统性减少候选；
  ② 去重保序，所以重排会改变粗粒度候选的输出次序（影响依赖候选顺序/位次的扩展索引）；
  ③ 当两个原始读音转换后字符串相同（如同音节异调），无论怎么重排，**键串不变**，
  这类变更在无声调键上是"静默无效"的。

> 三者关系的工程推论：**只看词典 diff 无法预测索引影响**，必须连同分词结果与建键
> `Style/heteronym/去重契约` 一起做"转换结果 diff"。

---

## 4. 词典更新实际影响哪些转换结果（影响矩阵）

以下场景均在本仓库新进程中实测（脚本见附录 A）。

### 4.1 仅更新单字库（`load_single_dict`，重排姓氏音到首位）

运营写入（节选）：

```python
load_single_dict({
    ord('解'): 'xiè,jiě,jiè',   # 姓氏音提首选
    ord('单'): 'shàn,dān,chán',
    ord('查'): 'zhā,chá,chái',
    ord('区'): 'ōu,qū',
    ord('纪'): 'jǐ,jì',
    ord('阚'): 'kàn,hǎn',
    ord('朴'): 'piáo,pǔ,...',
    ...
})
```

实测结果分两类：

**A. 分词后逐字走单字库的姓名片段——全部立即按新顺序转换：**

| 输入 | 更新前首选 | 更新后首选（NORMAL） | 更新后 `heteronym=True` 字位顺序 |
|---|---|---|---|
| `解东` | `jie-dong` | `xie-dong` ✓ | 解：`[xiè, jiě, jiè]` |
| `单雄信` | `dan-xiong-xin` | `shan-xiong-xin` ✓ | 单：`[shàn, dān, chán]` |
| `查良镛` | `cha-liang-yong` | `zha-liang-yong` ✓ | 查：`[zhā, chá, chái]` |
| `区杰` | `qu-jie` | `ou-jie` ✓ | 区：`[ōu, qū]` |
| `纪岚` | TONE `jì-lán` | TONE `jǐ-lán`（NORMAL 键仍为 `ji-lan`，被去重折叠） | 纪：`[jǐ, jì]` |
| `阚建军` | `han-jian-jun` | `kan-jian-jun` ✓ | 阚：`[kàn, hǎn]` |
| `覃辉` | `tan-hui` | `qin-hui` ✓ | 覃：`[qín, tán, yǎn]` |
| `盖叫天` | `gai-jiao-tian` | `ge-jiao-tian` ✓ | 盖：`[gě, gài]` |
| `朴树` | `pu-shu` | `piao-shu`（**全局字序误伤个案**，见 §6.2） | 朴：`[piáo, pǔ, ...]` |

同进程干净对照：`load` 前 `lazy_pinyin('解东') == ['jie','dong']`，
`load` 后立即为 `['xie','dong']`——**库无缓存，进程内新请求即时生效**。

**B. 命中词库的片段——单字库更新对它们零影响**（`_phrase_pinyin` 不查 `PINYIN_DICT`）：

| 输入 | 单字库重排了首字，但转换结果 |
|---|---|
| `解释`（解已被重排为 `xiè` 首位） | 仍 `jie-shi`，heteronym 仍 `[['jiě'],['shì']]` |
| `解数` / `姓解` | 仍 `xie-shu` / `xing-xie`（与运营方向恰好一致，但靠的是词库） |
| `查收` | 仍 `cha-shou` |
| `区域` | 仍 `qu-yu` |
| `快乐`（乐已重排 `yuè` 首位） | 仍 `kuai-le` |
| `单于`（单已重排 `shàn` 首位） | 仍 `chan-yu` |
| `仇姓` / `仇恨`（仇重排 `qiú` 首位） | 仍 `qiu-xing` / `chou-hen` |
| `乐毅` | 仍 `yue-yi`（词库本来就是 `yuè`） |
| `长江` / `李长江` | 仍 `chang-jiang` / `li-chang-jiang`（若运营把 `长` 全局重排为 `zhǎng`，这两个词也不变） |

### 4.2 仅更新词库（`load_phrases_dict`，上线姓名词组）

实测写入 `{'解东': [['xiè'],['dōng']], '查良镛': ..., '阚建军': ..., '区杰': ...,
'长江': [['zhǎng'],['jiāng']]}` 后：

1. **分词器前缀集立即扩充、切分改变**：

   | 输入 | 更新前分词 | 更新后分词 |
   |---|---|---|
   | `解东` | `['解','东']` | `['解东']`（`'解东' in mmseg.p_set`: False→True） |
   | `查良镛` | `['查','良','镛']` | `['查良镛']` |
   | `阚建军` | `['阚','建','军']` | `['阚建军']` |
   | `解东先生` | （`解东` 不存在时逐字） | `['解东','先','生']`（注：本快照词库无 `先生`，故 `先/生` 仍拆开） |
   | `李长江` | `['李','长江']` | `['李','长江']`，但 `长江` 词条值被覆盖，首选由 `chang` 变 `zhang` |

2. **被收录姓名的转换整体切换到词路径**：`解东 → xie-dong`、`查良镛 → zha-liang-yong`、
   `阚建军 → kan-jian-jun`、`区杰 → ou-jie`，且 `heteronym=True` 每字只剩词内指定的
   **单个候选**：`[['xiè'],['dōng']]`、`[['zhā'],['liáng'],['yōng']]`。
3. **未收录姓名/未命中串完全不变**：同一进程中 `纪岚` 仍是单字库旧序
   `[['jì','jǐ'],['lán']]`（首选 `jì`），`沈括` 仍 `shen-kuo`，`解释` 仍 `jie-shi`。
4. **覆盖已有词条会影响所有以该词为切分片段的输入**：覆盖 `长江` 后，
   `长江` 与 `李长江` 同时从 `cháng` 变为 `zhǎng`。

### 4.3 覆盖增补与删除（读音集合变化）

- 给只有单读音的 `黑` 增补 `hè`（追加）：`pinyin('黑', heteronym=True)` 由
  `[['hēi']]` 变为 `[['hēi','hè']]`，`lazy_pinyin('黑')` 仍为 `['hei']`
  → **扩展键增加、主键不变**。
- 再把 `hè` 前置：heteronym 变 `[['hè','hēi']]`，首选变 `hè`（NORMAL `he`、TONE `hè`）
  → **主键与扩展分区同时变**。
- 词典删除/回滚：`load_*` 无删除 API；进程内热删 `PHRASES_DICT` 键后转换回退逐字路径，
  但 mmseg 前缀集残留（§2.3）；单字库若以"新版本整串覆盖"方式回退则顺序/覆盖随调用值变化。

### 4.4 更新动作 × 索引键影响总矩阵

| 更新动作 | 作用层 | 首选键（主索引） | 扩展键（其余候选） | 分词副作用 |
|---|---|---|---|---|
| 单字库重排顺序（覆盖集不变） | 仅 char-path 片段 | 改变（粗风格同音折叠时可能不变） | 集合不变、顺序变；`[1:]` 分区成员互换 | `retrain` 但键集未变，切分不变 |
| 单字库追加读音（置尾） | char-path | 不变 | 增加候选键 | 无 |
| 单字库增补并置首 / 删音 | char-path | 改变 | 集合增减 + 分区变化 | 无 |
| 词库新增词条 | 新词键及其前缀 | 该串改为词内首读 | **通常塌缩为词内单候选** | 是：前缀集扩充，切分可能改变 |
| 词库覆盖已有词条值 | 所有命中该键的片段 | 改变为新词值 | 候选整体替换 | 键集不变则切分不变 |
| 词库删除/全量回滚 | 被删键 | 回退单字库首选 | 恢复单字全候选 | 前缀集只增残留；严格模式下切分回退逐字 |
| 升级随包 JSON（新 pypinyin 版本/数据版本） | 全量 | 可能大面积变化 | 可能增删改 | 分词器与前缀集随新键集重建（新进程） |
| 仅切换 `Style`（如 NORMAL→TONE） | 落键前转换 | 键串形态变化、折叠解除 | 候选数可能增多 | 无 |

---

## 5. 核心判断：首选键和扩展键会同时改变吗？

用"**旧词典构建的索引快照** vs **新词典下的实时查询转换**"做同进程对照
（先按上线前词典快照保存主/扩键，再加载新词典重算；键风格 `Style.TONE`，
主键取 `lazy_pinyin`，扩展键取 `heteronym=True` 每字 `[1:]`，与题述索引结构同构）：

| 联系人 | 旧主索引键（快照） | 旧扩展键（`[1:]`） | 新查询主键 | 新查询扩展键 | 主键变？ | 扩展分区变？ |
|---|---|---|---|---|---|---|
| `解东` | `[jiě, dōng]` | `[[jiè, xiè], []]` | `[xiè, dōng]` | `[[jiě, jiè], []]` | 是 | **是，成员换位** |
| `单雄信` | `[dān, xióng, xìn]` | `[[chán, shàn], [], [shēn]]` | `[shàn, xióng, xìn]` | `[[dān, chán], [], [shēn]]` | 是 | **是，成员换位** |
| `查良镛`（同时加姓名词） | `[chá, liáng, yōng]` | `[[zhā, chái], [liǎng], []]` | `[zhā, liáng, yōng]` | `[[], [], []]` | 是 | **是，候选塌缩** |
| `区杰` | `[qū, jié]` | `[[ōu], []]` | `[ōu, jié]` | `[[qū], []]` | 是 | **是，成员换位** |
| `纪岚` | `[jì, lán]` | `[[jǐ], []]` | `[jǐ, lán]` | `[[jì], []]` | 是（TONE） | **是，成员换位** |
| `阚建军`（同时加姓名词） | `[hǎn, jiàn, jūn]` | `[[kàn], [], []]` | `[kàn, jiàn, jūn]` | `[[], [], []]` | 是 | **是，候选塌缩** |

由此得到明确判断：

1. **纯顺序调整（覆盖集不变）下，主索引键与"按 `[1:]` 划分的扩展键"会同时错位。**
   以 `解` 为例，旧序 `[jiě, jiè, xiè]`：旧主键含 `jiě`，旧扩展含 `xiè`；
   新序 `[xiè, jiě, jiè]`：新查询主键含 `xiè`（该串在旧索引里只存在于扩展侧），
   新查询扩展首项是 `jiě`（该串在旧索引里只存在于主侧）。若检索侧只拿新主键打旧主索引、
   或只拿新扩展键打旧扩展索引，就会出现**方向性 miss**；即使查询同时 fan-out 主+扩，
   也只能靠跨分区命中兜底，且主索引的"首选精确匹配/加权"语义已经失效——这就是"悄悄分叉"。
   注意：所有读音的**并集没有变**，所以分叉不是"少了读音"，而是**主/扩归属与优先级快照过期**。

2. **词库新增姓名条会让主、扩两侧的变化不同质**：主键变成运营指定音（符合预期），
   但查询侧扩展候选从"单字库全多音字"塌缩为"词内单读"。若存量扩展索引是按旧的逐字
   heteronym 构建的（如 `查良镛` 旧扩展含 `zhā/chái/liǎng`），新查询根本不再生成这些
   扩展键，新旧候选契约不一致；反之若索引也用新词典重建，这类姓名将**没有扩展索引**，
   多音字召回能力（如用户输入旧读音 `cha-yong` 之类的容错）会下降。

3. **覆盖增删只改变扩展集合；但只要运营把指定音放到首位（典型的"调整顺序"诉求），
   主键也同时改变**，情形回到第 1 点。

4. **去重/风格层可能让"同时改变"在某些键上表现为"都没变"**：如 `纪` 在 `NORMAL`
   键上新旧首选都是 `ji`，主/扩字符串层面无差异；但在带调键、声母/首字母候选顺序上
   仍有差异（§3 表）。因此对账必须按**实际建键的 Style 与去重规则**进行，不能只看
   原始词典 diff。

5. **库本身没有词典版本概念**：转换函数无版本参数、无结果缓存、不返回数据来源
   （单字/词库/钩子），索引文档里若不自行记录 `dict_version`，事后无法判断某条键是
   哪版词典的产物，分叉无法被发现和修复。

---

## 6. 为什么只更新一类词典不足以保证所有姓名采用运营指定读法

### 6.1 两条查表路径是"互斥覆盖"，不是"合并增强"

`DefaultConverter._phrase_pinyin`（`converter.py:254-262`）的逻辑是：

```python
if phrase in PHRASES_DICT:
    pinyin_list = deepcopy(PHRASES_DICT[phrase])   # 词库说什么就是什么
else:
    for han in phrase:
        py = self._single_pinyin(...)             # 才查 PINYIN_DICT
        pinyin_list.extend(py)
```

- 只改**单字库**：所有词库命中片段（包括大量"姓名恰好是词"或"姓名中包含词片段"的情况，
  如 `乐毅`、`尉迟`、`李长江` 中的 `长江`、`仇姓`）不受影响。运营若用全局字序表达
  姓氏音，会与词库中固化的常用词读音形成两套权威，且**词库优先**，运营的字级调整在
  这些片段上被静默忽略。
- 只改**词库**：影响面严格限于"分词输出片段 `in PHRASES_DICT`"。本快照 47,111 条词中
  **没有单字键**，且词表覆盖的是通用词/专名（实测 `先生`、`学生`、`老师`、`建议`、
  `电话`、`手机`、`联系人`、`姓名`、`中心` 均未收录）。真实联系人姓名形态万千
  （`沈括`、`纪岚`、`单县`、`解东`、`阚建军` 这类"罕姓 + 任意名"在旧词库下全部逐字），
  不可能靠预先收录全部姓名来覆盖；未被词库命中的姓名继续使用单字库旧首选。

### 6.2 全局字序无法表达"同字不同人/不同上下文"的个案

运营诉求是"**这些联系人**采用指定读法"，而 `load_single_dict` 改的是**全局字级默认序**，
对所有出现该字的输入生效。实测反例：

- `朴` 的单字列表为 `pǔ, piáo, pò, pū, pō`。若运营为姓氏联系人把 `piáo` 提首位，
  则逐字路径的人名 `朴树`（该公众人物约定读 `Pǔ Shù`）会被改成 `piao-shu`；
  而词库中的 `朴素`/`朴实` 因命中词库仍保持 `pǔ`——结果是同一字在不同姓名/词语中
  由不同层决定，行为不可预期。
- 类似地，`解`（姓氏 `xiè` vs 解脱/解释 `jiě` vs 解元/押解 `jiè`）、
  `单`（姓氏 `shàn` vs 单于 `chán` vs 单位 `dān`）、`查`（姓氏 `zhā` vs 检查/调查 `chá`）、
  `区`（姓氏 `ōu` vs 区域 `qū`）、`仇`（姓氏 `qiú` vs 仇恨 `chóu`）、
  `纪`（姓氏 `jǐ` vs 纪念 `jì`）、`盖`（姓氏 `gě` vs 盖子 `gài`）都存在
  "字级姓氏规则"与"词级常用读音"的冲突。

正确的层级应当是：**联系人/姓名级显式覆盖 > 词库消歧 > 单字库有序基线**，
而任何只动其中一层的做法都会在另一层留下漏网或误伤。

### 6.3 分词是词库的"第二张脸"，更新词典会同时改切分

mmseg 的前缀集在导入时由 `PHRASES_DICT.keys()` 训练（`mmseg.py:111-112`），
`load_phrases_dict` 后自动 `retrain`（`core.py:53`）。新增姓名词条不仅提供读音，
还把该串的所有前缀加入匹配集，使最大正向匹配把姓名切成一个片段（§4.2 实测）。
这意味着一次词库更新同时改变：① 切分边界；② 命中哪张表；③ 候选数量与主/扩形态。
若上线只关注读音值 diff、不跑分词 diff，就会遗漏"原本逐字的姓名突然变成词路径、
扩展候选塌缩"这类影响。反过来，业务也可以**主动利用分词契约**：传入预先分好词的列表
（`core.py:93-100` 对 list 输入的处理、`docs/faq.rst` 推荐的 jieba 接入方式），
把"切分"这一层纳入自己的控制。

### 6.4 去重与风格会掩盖或放大变更

- 无声调/首字母/声母风格下，同音异调或同声母候选被 `_remove_dup_and_empty` 折叠
  （§3），部分顺序调整在键层面无变化，监控若只比对最终键会误判"词典更新未生效"或
  "无影响"；
- 去重保序使得重排改变粗粒度候选的排列，依赖候选顺序做优先级/加权的扩展索引会受影响；
- `Style.INITIALS` 下 `y/w/yu` 开头字可能返回空串（`docs/faq.rst` 有专节），
  用声母风格做主键还会引入空键兜底 `['']`（`utils.py:32`）的脏数据风险。

### 6.5 进程与部署语义使"上线"本身不等于"全链路同一版本"

- 词典是**进程级全局可变状态**：索引构建作业、在线查询服务、各 worker/副本是不同进程，
  `load_*` 只改变调用它的进程；新镜像/新 JSON 发布则需要所有角色重启或显式热加载。
- 默认 copy 模式下，运行时词典与 JSON 加载原对象不是同一引用（§2.1）；
  热替换 `pypinyin_dict.pinyin_dict` 模块数据无效。
- 热加载 API 只有增量 `update`、前缀集只增不删（§2.3），**不具备干净的全量替换/回滚语义**；
  滚动发布期间新旧版本进程共存，若查询请求落到旧进程或索引由旧版本构建，分叉依旧。
- pypinyin 不提供词典版本/指纹，业务若不在索引元数据和请求链路中自带版本，
  就无法保证"索引键版本 = 查询转换版本"。

**小结：** 要让**所有**联系人姓名确定性地采用运营指定读法，必须同时满足：
单字库给出正确的覆盖与基线顺序、词库/联系人覆盖处理上下文与个案、分词边界可控且与词典同源、
建键风格与去重契约固定、索引与查询使用同一词典版本并完成存量重建。缺任何一层，
都会在 §4 矩阵的某一类输入上留下旧读法或主/扩错位。

---

## 7. 迁移与上线建议

### 7.1 词典治理：建立版本化的三层发音数据

1. **单一事实源 + 版本号**：运营调整走变更单，产出带版本（如 `dict-2026-12-07.1`）、
   审批人、生效时间、回滚版本、数据指纹（两份 JSON 的 sha256 + pypinyin 版本）的发布物。
   建议三层分离：
   - **单字基线表**：`码位/字 → 有序读音列表`，表达全局默认顺序（含姓氏优先策略）；
   - **词组/姓名消歧表**：`字符串 → 每字有序候选`，承载通用词消歧与批量姓名规则；
   - **联系人级覆盖表**：`contact_id（或联系人唯一键）→ 显式读音序列/拼音键`，
     优先级最高，专门处理"朴树"这类个案和运营对特定联系人的指定。
2. 联系人级指定**不要**通过全局单字重排实现：优先写入联系人覆盖表，或用
   `load_phrases_dict({全名: [[...]]})` 注册姓名词条，或封装自定义
   `Pinyin(converter=...)` 在 `post_pinyin`/`pre_convert_style` 钩子注入
   （`converter.py:71-87, 228-241`）。这样影响面可枚举、可对账、可按联系人回滚。
3. 姓名词条若要保留多音字召回，应在词值里**显式列出多候选**（格式支持，参照内置
   `朝阳 [['zhāo','cháo'],['yáng']]`），或在键构建层对词路径片段合并单字库候选，
   并把该合并规则写进键契约（见 7.3）。

### 7.2 发布与加载：保证所有进程、所有角色同一版本

4. **首选发布方式：随服务发布版本化词典文件/依赖版本，滚动重启全部进程**
   （索引离线作业、查询服务、召回/补全服务）。pypinyin 在 import 时加载 JSON，
   新进程天然使用新版本；启动时记录并上报词典指纹与 pypinyin 版本。
5. 若必须在线热加载，封装统一的 `apply_dictionary_version(version)` 并满足：
   - 对 `pypinyin.constants.PINYIN_DICT / PHRASES_DICT` **同一对象原地更新**
     （`clear()` 后 `update()`，或直接复用 `load_single_dict/load_phrases_dict` 的
     update 语义）——切勿替换 `pypinyin.pinyin_dict.pinyin_dict` 模块属性
     （converter/core 持有 constants 的副本引用，实测不同对象）；
   - 全量替换/回滚时**重建 mmseg 前缀集**：当前 `PrefixSet.train` 只增不清，
     需要先清空 `_set` 再用当前 `PHRASES_DICT.keys()` 训练，或重建 `Seg` 并替换
     `pypinyin.seg.mmseg.seg` 单例（注意 `simpleseg.seg` 以模块属性方式引用 `mmseg.seg`，
     替换 `mmseg.seg` 属性即可生效）；
   - 加写锁/版本栅栏，避免转换线程与词典更新并发观察到半更新状态
     （dict 单项查找/替换受 GIL 保护，但"两份词典 + 前缀集"的多对象切换需要一致性栅栏）；
   - 热加载后立即在金丝雀请求上校验黄金集，并暴露 `dict_version` 指标。
6. 用配置中心/镜像 tag 锁定索引构建集群与查询集群的词典版本；滚动窗口内允许版本共存，
   但查询必须能读取索引文档的 `dict_version` 并做版本路由（见 7.4）。
7. **回滚预案优先整体回退发布物并重启**（语义干净）；热加载回滚需配合 7.2.5 的前缀集重建，
   不能只再调一次 `load_*`（它无法删除新词条/恢复旧顺序之外的结构）。

### 7.3 统一"键生成契约"，索引侧与查询侧共用同一组件

8. 抽一个共享库 `PinyinKeyBuilder`（离线建索引与在线查询同一份代码），显式固定：
   - `Style`（建议主键用带调 `TONE`/`TONE3` 或同时建 `NORMAL` + 首字母/声母多字段，
     避免纯无声调键折叠声调差异；不要把 `INITIALS` 当唯一主键，注意 `y/w/yu` 空串）；
   - `heteronym` 展开方式与笛卡尔积粒度（按字位组合还是逐字多值字段）；
   - **主/扩划分**：建议主索引 = 每字位 `rank=0`；扩展索引 = 全部候选并保留
     `rank/source(single|phrase|override)`，或明确就是 `[1:]` 且接受重排后成员交换的事实；
   - 去重规则（直接依赖 pypinyin 的 `_remove_dup_and_empty`，还是业务自行去重）；
   - 分词策略（用 pypinyin 默认 mmseg，还是接入业务分词后传 list；**索引与查询必须一致**，
     传入 list 时注意 `core.py:93-100` 对 `UltimateConverter` 的原样保留逻辑）；
   - `errors`、`v_to_u`、`neutral_tone_with_five`、`tone_sandhi` 等参数；
   - 输出附带 `dict_version / pypinyin_version / key_profile`。
9. 索引 mapping/文档增加元数据字段：`pinyin_dict_version`、`pypinyin_version`、
   `key_profile`（风格+展开+去重+分词规则版本）。这是事后对账与版本路由的前提。

### 7.4 新词典上线 = 存量索引重建，用双索引灰度消除分叉

10. **不要期望"查询侧换新顺序"自动修好旧索引。** 主索引键是旧词典首选的不可变快照
    （§5 对照表）；新查询键打旧索引会 miss 或跨分区错配。标准流程：

    ```
    ① 词典版本评审 + 黄金集/影响面 diff（分词 diff、主/扩键 diff、去重后键 diff）
    ② 用新版本离线全量重建 contacts_pinyin_v<N+1>（新索引/新字段），写入版本元数据
    ③ 全量对账：旧键快照 vs 新键，按变更类型分类计数并抽样人工复核：
         - 主键翻转（如 解东 jie→xie）
         - 主/扩分区交换（重排导致 [0] 与 [1:] 互换）
         - 扩展候选塌缩/扩充（词路径切换、覆盖增删、去重折叠）
         - 粗风格无变化（键串相同，仅顺序/调号变化）
       校验硬指标：运营指定的每个联系人读法必须出现在新主键（或约定的最高 rank）
    ④ 查询侧灰度：切换期同时生成新旧两套键 / 双查新旧索引，或按索引 dict_version 路由；
       保证重建完成前召回与主命中不跌
    ⑤ 监控零结果率、主索引命中率、扩展命中率、姓名精确匹配率、Top miss；
       金丝雀→小流量→全量切别名
    ⑥ 保留旧索引与旧词典版本一个回滚窗口；回滚=路由切回旧索引+词典版本回退
    ```

11. 对业务方"**新请求立即采用新顺序**"的诉求：查询进程加载新版词典后转换确实即时生效
    （实测同进程 `load_*` 后下一次调用即返回新顺序，无缓存）；但"立即生效"只解决
    **查询侧**。在 ② 重建与 ④ 双读完成前，必须用双套键/双索引兜底，否则新顺序与
    旧索引的分叉会以 miss 形式暴露。若业务接受短期双读成本，也可先让查询侧双跑新旧
    转换并合并候选，再推进重建。

### 7.5 验证与长期防护

12. 把本报告附录 A 的用例固化为**黄金回归测试**，同时断言分词结果与各 Style 下的
    主/扩键；新增"词典版本对账测试"：固定旧版快照键 → 应用新版 → 分类 diff，
    并对运营变更清单逐人断言指定读音优先级。
13. 上线 checklist 中强制包含：影响面分析（哪些码位/词条变化、是否触发分词变化、
    主/扩键是否改变、去重后是否折叠）、所有角色词典版本一致性检查、重建/双写/回滚预案。
14. 可在内部封装层补齐 pypinyin 的能力缺口（或向上游反馈）：词典版本指纹、
    整体替换 + 前缀集原子重建的 reload API、转换结果的数据来源标注
    （单字库/词库/自定义钩子），让"索引版本与查询版本对齐"可以被工具强制而不是靠约定。

---

## 8. 给业务方的一句话决策

> 新词典上线后，**在线转换会立刻按新词典出结果，但已建索引里的主/扩键是旧词典的快照**；
> 单改单字库会被词库消歧拦截、单改词库覆盖不到未登录姓名，重排还会让主索引与扩展索引
> 的成员互换。正确做法是把运营读法沉淀为"单字基线 + 姓名/词组消歧 + 联系人级覆盖"
> 三层版本化数据，统一索引与查询的键生成契约，然后**按词典版本全量重建索引并双读灰度对账**，
> 而不是只发布词典、让新旧两侧各自运行。

---

## 附录 A：关键复现实验（本仓库实测）

运行环境：仓库根目录 `/srv/fb2/morning2011/0251-python-pinyin-3-d1a0460e`，
`python3` 直接从仓库导入 `pypinyin`（`pypinyin.__file__` 指向仓库）。
字典/转换测试子集：`python3 -m pytest tests/test_pinyin.py tests/contrib/test_mmseg.py -q -o addopts=""`
→ `254 passed, 2 skipped`（全量 `1015 passed`；`tests/test_cmd.py` 10 个失败为
非交互环境下 stdin 捕获的环境问题，与词典逻辑无关，且本次未修改任何源码）。

**A1. 基线转换快照**（新进程）：

```python
from pypinyin import pinyin, lazy_pinyin, Style
from pypinyin.seg.simpleseg import seg
for t in ['解东','解数','姓解','单雄信','单于','查良镛','区杰','尉迟恭',
          '乐毅','李长江','纪岚','阚建军','沈括','朴树','什么','先生']:
    print(t, '/'.join(seg(t)), lazy_pinyin(t),
          pinyin(t, style=Style.TONE, heteronym=True))
```

输出摘要见 §3 表格。

**A2. 仅单字库重排**（新进程执行 §4.1 的 `load_single_dict(ops)` 后重跑 A1），
关键输出：

```
解东   seg=解/东   primary=xie-dong        hetero=[['xiè','jiě','jiè'], ['dōng']]
单雄信 seg=单/雄/信 primary=shan-xiong-xin hetero=[['shàn','dān','chán'], ['xióng'], ['xìn','shēn']]
解释   seg=解释     primary=jie-shi         hetero=[['jiě'], ['shì']]   # 词库命中，不受影响
长江   seg=长江     primary=chang-jiang   hetero=[['cháng'], ['jiāng']]
```

同进程即时生效对照（新进程）：

```python
from pypinyin import lazy_pinyin, load_single_dict
print(lazy_pinyin('解东'))                 # ['jie', 'dong']
load_single_dict({ord('解'): 'xiè,jiě,jiè'})
print(lazy_pinyin('解东'))                 # ['xie', 'dong']
```

**A3. 仅词库更新 + 分词副作用**（新进程）：

```python
from pypinyin import lazy_pinyin, pinyin, load_phrases_dict
from pypinyin.seg.simpleseg import seg
from pypinyin.seg import mmseg
print(seg('解东'), '解东' in mmseg.p_set)  # ['解', '东'] False
load_phrases_dict({'解东': [['xiè'], ['dōng']],
                   '查良镛': [['zhā'], ['liáng'], ['yōng']],
                   '长江': [['zhǎng'], ['jiāng']]})
print(seg('解东'), '解东' in mmseg.p_set)  # ['解东'] True
print(lazy_pinyin('解东'), pinyin('解东', heteronym=True))
# ['xie', 'dong'] [['xiè'], ['dōng']]   ← 扩展候选塌缩为单读
print(lazy_pinyin('李长江'))              # ['li', 'zhang', 'jiang']（覆盖已有词）
print(lazy_pinyin('纪岚'))                # ['ji', 'lan']（未收录，单字库旧序未动）
```

**A4. 新旧索引/查询分叉模拟**：先对联系人集合保存
`main=lazy_pinyin(t, style=TONE)`、`ext=pinyin(t, TONE, heteronym=True)` 的 `[1:]`，
再执行 A2+A3 的更新后重算，得到 §5 对照表。

**A5. 去重折叠与前缀集残留**：

```python
from pypinyin import pinyin, Style
pinyin('纪', style=Style.NORMAL, heteronym=True)          # [['ji']]
pinyin('解', style=Style.FIRST_LETTER, heteronym=True)    # 重排后 [['x', 'j']]

from pypinyin.constants import PHRASES_DICT
from pypinyin.seg import mmseg
load_phrases_dict({'测试名': [['cè'], ['shì'], ['míng']]})
assert '测试名' in mmseg.p_set
del PHRASES_DICT['测试名']
assert '测试名' in mmseg.p_set      # 前缀集只增不删
from pypinyin.seg.simpleseg import seg
print(seg('测试名'))                 # ['测', '试', '名']（严格模式回退逐字）
```

**A6. 数据统计**：

```python
import json
pd = json.load(open('pypinyin/pinyin_dict.json', encoding='utf8'))   # 41923 键
ph = json.load(open('pypinyin/phrases_dict.json', encoding='utf8'))   # 47111 键
sum(1 for k, v in ph.items() if any(len(c) > 1 for c in v))          # 2（朝阳、那些）
sum(1 for k in ph if len(k) == 1)                                    # 0（无单字词条）
sum(1 for k, v in ph.items() if len(v) != len(k))                     # 0（字位长度全部对齐）
```

## 附录 B：关键代码位置索引

| 关注点 | 位置 |
|---|---|
| 单字库/词库全局对象装配与 copy、环境变量开关 | `pypinyin/constants.py:14-27` |
| JSON 词典加载（码位键转 int） | `pypinyin/pinyin_dict.py:13-22`、`pypinyin/phrases_dict.py:14-20` |
| `load_single_dict` / `load_phrases_dict`（update + retrain） | `pypinyin/core.py:19-53` |
| 主转换入口与分词调度 | `pypinyin/core.py:89-109` |
| `lazy_pinyin`（heteronym=False，首选键） | `pypinyin/core.py:111-137` |
| 模块级 `pinyin` / `lazy_pinyin`（新建 UltimateConverter） | `pypinyin/core.py:226-282`、`pypinyin/core.py:329-388` |
| `DefaultConverter.convert`（词/非汉字分流、末尾去重） | `pypinyin/converter.py:34-69` |
| 词库精确命中优先、否则逐字单字库 | `pypinyin/converter.py:243-262` |
| 风格转换时 heteronym=False 只取 `item[0]` | `pypinyin/converter.py:264-282`（关键行 `276`） |
| 单字读音 `PINYIN_DICT[ord(han)].split(',')` | `pypinyin/converter.py:284-304`（关键行 `303`） |
| 保序去重与空候选兜底 | `pypinyin/utils.py:15-34` |
| 汉字/非汉字切段 + mmseg 调用 | `pypinyin/seg/simpleseg.py:11-21` |
| 最大正向匹配与严格有效词判定 | `pypinyin/seg/mmseg.py:18-81`（关键行 `39`） |
| 前缀集训练（只增） | `pypinyin/seg/mmseg.py:91-108` |
| 全局分词单例（`no_non_phrases=True`）与 `retrain` | `pypinyin/seg/mmseg.py:111-140` |
| 自定义词典官方用法说明 | `docs/usage.rst:89-119`、`docs/faq.rst:9-35`、`docs/faq.rst:46-63` |
| 自定义词典与分词测试 | `tests/test_pinyin.py:162-192`、`tests/contrib/test_mmseg.py:106-140` |
