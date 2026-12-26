# 页计划参考

所有示意值只解释接口。用原工单的事实和单位替换。输入只读，文本用 UTF-8，相对路径以输入目录为根，幻灯片页码从 1 开始，槽号取 XML 的 idx。原生写入只用 Python 3.9+ 标准库。依赖与端到端示例见 [SUBMISSION.md](SUBMISSION.md)。

<a id="edit"></a>
## 编辑与改编

顶层 `template`、`start`、`case`、`workorder` 可指定文件路径。工单中的 mode、audience 原样写入计划。操作按每页决定。

- **同模板局部编辑**。原稿和目标同尺寸且布局兼容时，对指定页用 `"from":2,"patch":{"5":{"find":"early finding","text":"preliminary finding"}},"reason":"按审阅意见统一术语"`。键 5 是 inventory 中形状 id。局部替换要求在目标中唯一命中。跨同一段的相邻文字片段时核对样式后可在 find 同级加 `"across_runs":true`，新串沿用首个片段样式，保留两侧文字。不会跨越换行或字段。改原生表格可写 `"patch":{"7":{"cell":"B2","find":"0.10","text":"0.100"}}`，列、行均从含表头的左上角算起，合并格选主格。每个形状一次定位一处。替换整个单段形状可用 `"patch":{"5":"整段新文字"}`，只保留首 run 样式。未改页用 `"from":1,"keep":true,"reason":"保留原图及方法"`。两者均需给改后实际 title、role、seconds 和 refs，不能另给 body 或 blocks。keep 原页 XML 按字节复制，图像、图表和内嵌数据引用迁移到新包。原备注存在且不需修改时省略 notes，默认原样复制备注 XML。无原备注时补全讲稿。明确给新 notes 会重写备注，可能损失备注原样式。顶层或页级 annotate_notes 控制是否追加定位，页级优先。改写或新建时默认追加。actual_notes 记录实际交付的备注正文。检查所有文本差异和演示中的链接。幻灯片保留不等于保留评论、宏、节、自定义放映、签名或动画行为。
- **换受众、版式或语言**。按目标布局重排，用 `"from":[2,3],"reason":"合并同一实验的设计和对照"` 配合新 title 和 blocks。来源列表可一对多或多对一。起始稿的图、表、定义、脚注、符号和需要保留的文本须从原稿/原文读取并显式绑定到目标页。不能仅写 from 就假定自动迁入。对照原稿逐页清点，仅在允许省略时写顶层 `"drop":{"4":"与第 3 页重复，保留在第 3 页讲稿"}`。尺寸不同时不可直接复用旧的绝对坐标。
- **从材料新建**。无对应旧页时省略 from。模板示例页不进入最终页序。需要保留示例页本身及其图文时把该演示文件也指定为 start，在计划中明确复用。
- **版本**。设 `"version":"v2","revision":"第 2 页保留原始小数位并调整图注"`。每次从不可变输入重编。version.json 保存文件 SHA-256 和前版历史，work/history 包含旧文件，恢复时复制旧 plan.json 后重建，或复制快照到另一目录逐文件比对 run.json。不要覆盖未备份的手工编辑。

<a id="blocks"></a>
## 槽位、图和表

每页给 body 或 blocks 二选一。布局在 `inventory["files"][模板路径]["layouts"]`。主标题默认占 title/ctrTitle，其余按布局顺序分配。下例适用于 idx 1 和 2 这两个实际内容槽。每块只选 text、table、image、chart 中的一种。

```json
"blocks":[
  {"slot":1,"table":[["组别","读数 (mV)"],["A","0.050"],["B","0.075"]],
   "widths":[1,1.4],"pt":18,"caption":"表 2　单次测量，不能判断变异。","refs":["material.json::#/table2"]},
  {"slot":2,"text":[{"text":"比较范围","bold":true,"color":"accent1"},"相同条件下的两次读数"],
   "pt":20,"claim":"仅支持描述性比较","refs":["material.json::#/method"]}
]
```

- `text` 接受字符串或段落数组。术语随原文，短句、对齐的数量和充足留白优先。在顶层或单页用 `"style":{"title_pt":30,"body_pt":21,"caption_pt":14,"gap":10}` 调整字号和段间距。模板字号有强制规定时改为对应值，指定 null 可在真实文字槽继承字号。缺省字体和颜色来自母版主题。可设 font、bold、color（主题色名或六位 RGB）、anchor（t/ctr/b）、align（l/ctr/r）。`title_style` 可覆盖标题样式、slot 和 box。指定字体先用 fc-match 和 PDF 核实。顶层 fonts 可列入需核查的字体。禁止用缩到无法阅读的字号解决超限。
- `box:[x,y,w,h]` 为幻灯片左上角起的**点**坐标，默认取真实槽位框。`"slot":null` 配合 box 才表示自由形状。额外来源行、页码、非固定页脚可用页内 `"extras":[{"text":"来源　表 2","box":[42,454,400,22],"pt":14}]`。先按母版实际位置调整，勿覆盖固定元素。没有足够槽位时先合并同一段落或换合规布局，禁止重复 idx。自定义的自由文本框不是母版占位符。若布局只有固定装饰或命名形状，核实能否叠加文字，记录限制。默认不启用隐藏的日期、页码和页脚。
- `{"image":"图像行ID","caption":"原图号、图意与出处","alt":"说明"}` 直接用真实文件或起始稿图片的 id。PNG/JPEG 按原比例完整置入，导出核对原稿是否曾裁切或加过标注。论文图可用 `{"image":{"id":"PDF页ID","crop":[52,130,540,412]},"caption":"原图与出处"}`，需 PyMuPDF，坐标是未旋转 PDF 页面左上角起的 x0,y0,x1,y1 点数。先看原页再定框，轴、图例、分图字母不可截断。位图仅作原图引用，缺数字不可描猜。缺图时回到可核文本，明确缺失，不能造图。
- `{"chart":[["条件","电压 (mV)"],["A","0.050"],["B","0.075"]],"kind":"bar","caption":"表 2 数据，单位 mV"}` 生成可编辑图表和真实内嵌工作簿。第一行列名，第一列类别，其余只允许十进制原始数值，单位写在列名和图注中。类别有序且有连接依据才用 line。柱从零基线比较。检查 PDF 标签符号、精度和图例。标签密集可设 labels 为 false 并提供精确表格。缺失、非等距自变量、对数轴、区间、显著性符号、精确格式或无法满足图内字号时优先用带单位的可编辑 table 或原图。可用 caption_h 调整预留高度，widths 为各列相对宽度。表格用字符串保留末尾零。
- 在需要页脚的新建/重排页，顶层或页级用 `"footer":{"text":"研究组例会","number":true,"date":"会议日期"}`，只写实际需要的键。走真实 ftr、sldNum、dt 槽，日期为静态文字，页码为动态字段。封面可设 `"footer":false`。科研引用用 caption 或有 refs 的 extras。针对遮挡，未显式给 box 的内容会尝试在原槽内部避让固定图文，严格原坐标用 `"style":{"inset_fixed":false}`。口头过渡放在 notes。只有明确需要放映转场时，重排或新页可加 `"transition":"fade"`。keep/patch 保留原稿转场。
- 公式保留原符号、编号和成立条件。简单式用可编辑 Unicode，复杂排版用原图加可复制原式和释义写入 notes，标明公式图像本身不可直接编辑。若要求原生公式须另行实现并验证，否则声明部分完成。

<a id="contract"></a>
## 证据与契约

### 把一条主张和它的证据放在一起

先从原文列出独立事实，后写幻灯片。全文记录在 work/evidence.jsonl，reading.jsonl 的 label、prior、schematic 等只是检索提示。PDF 定位按文件页序计数，正文印刷页码可写在图注或讲稿。JSON 用转义后的 JSON Pointer，CSV/TSV 用逻辑行号。用 `--search` 读完整来源，再复制连续原串作 quote。PDF 换行也算字符。一个实验有多张表时，分别保存表头、行名、读数、单位与脚注，不把相邻的数字自动组成一组。

以下为 [合成示例](examples/demo.py) 的部分字段。顶层 facts 可复用同一处精确引文。每页和块用 refs 引用，块未设置时继承页级来源。页级 refs 还应支持标题、讲稿、claim 和 uncertainty。

```json
{
  "facts":{
    "short":{"id":"note.pdf::p.2","quote":"Short window 3.75 mV","kind":"result","owner":"本研究"},
    "long":{"id":"note.pdf::p.2","quote":"Long window 2.50 mV","kind":"result","owner":"本研究"},
    "table":{"id":"note.pdf::p.2","quote":"Table 2. Mean absolute error by window.","kind":"result","show":"Table 2","pages":[2]},
    "limit":{"id":"note.pdf::p.2","quote":"Only one trace was available.","kind":"limit","show":"一条记录","where":"slide","pages":[3]}
  }
}
```

- facts 只用于有文字的依据。每项默认必引，设 required 为 false 可作为候选。pages 是允许落点，至少一个符合才算通过。show 是要求落地的成品原串，可为语言转换后的短语或字符串数组，默认在同一目标页正文全部出现。where 可取 slide、notes 或 either。没有 show 时只查是否引用该段，不证明事实已写上页。比较精确数字时保留符号、小数位和百分号。对纯图片请另查可见图注和图像。kind 可写 question、method、result、limit、theory、prior、background 或 schematic。owner 写实际归属，口头与书面也要明确区分。脚本只提示部分可疑归属，无法判定自然语言蕴涵。
- 原生表格或图表示例。下列为某页的部分字段。差值用前者减后者，实际标题或讲稿写出 1.25 mV，另在讲稿说明计算口径。

```json
{
  "refs":["@short","@long","@table"],
  "calc":[{"op":"diff","args":["@short","@long"],"digits":2,"unit":"mV"}],
  "blocks":[{
    "slot":1,
    "table":[["Filter","Mean absolute error (mV)"],["Short window","3.75"],["Long window","2.50"]],
    "cell_refs":{"B2":"@short","B3":"@long"},
    "unit_ref":{"id":"note.pdf::p.1","quote":"mV"},
    "caption":"Table 2. Mean absolute error by window."
  }]
}
```

- cell_refs 的 B2 含表头和行名偏移。给数字格包含条件的短引文。译名与原名不同可写 `"B2":{"id":"@short","source_label":"Short window"}`，另核对翻译。多单位表用 `"unit_refs":{"B":{"id":"note.pdf::p.1","quote":"mV"}}` 逐列表头核实。单格与标题都要写对。只有 CSV、TSV 或 JSON 数组中行名唯一、宽度一致且列序相同时才尝试按位置推断，换列须设 reordered_columns 为 true 并显式绑定。未绑定的数字只能核对候选，不能排除移行或错列。
- calc 只对有依据且比较口径相同的两个数复算。args 引用各含一个完整值的原文。diff 为 a−b，ratio 为 a/b，change_pct 为 100×(a−b)/b 且要求正基线，pp 对两项百分数作百分点差。digits 是四舍五入后保留的小数位。pp 的结果后写“个百分点”或 “percentage points”。单位自查量纲，计算器不做物理单位换算。仅在结果允许派生时使用。更复杂的推导用页级 `"derived":{"2.50":"等权均值，原表 A 的两次观测 (2.00+3.00)/2，保留两位"}`，必须列入真实操作数 refs，另写复算记录。derived 是人工说明，不能用它掩盖未找到的证据。
- 图表编号按种类和编号分别检查。保留分图字母、补充材料前缀、原始单位、误差定义、比较对象与样本条件。可对必须照录的原文加顶层 `"retain":[{"id":"note.pdf::p.2","quote":"Table 2","pages":[2],"where":"slide"}]`。retain 核对原串与引用，和允许译文的 show 分开用。仅有图号相同不保证图片内容正确。
- required 为必留证据 id 列表。required_paths 指定需逐行引用的文件，required_prefixes 按 `material.json::#/results/` 等前缀选行。omit 为可省略的行 id 到原因。coverage.json 列出所有行的去向。整页 PDF 引用无法证明该页上所有事实均覆盖，逐条必留的内容用独立 facts 和 show。若原要求全源覆盖，先列出所有正文、图、表、条件与附录的去向，再查未映射条目，不能把全文件 id 机械塞入每页。

### 输出契约与回读

- result.json 默认含 case_id、status、main_result、editable_source、export_artifact、previews、content_map、outline、compliance_checks、timing、sources、change_log、uncertainty、exceptions 等。可在计划中给 main_result 写有原文支持的总判断。fields 添加原契约要求的独有信息，如 `"fields":{"method_summary":"同一段信号下比较两种窗口"}`。不要覆盖运行状态。
- 如需用实物路径替代内联内容或改名，用 `"deliver":{"deck":"editable_source","content_map":"content_map_path","preview":"export_artifact"}`。可用 notes_path、checks_path、change_log_path、speaker_notes、render_record、artifacts 等源键，见 build.py 的 aliases。只在原契约要求时转换。封闭根对象按 additionalProperties 限制保留字段，独立 full_record.json 保留原始结果。脚本核对常见字段声明、类型、必填、枚举、长度和本地引用。对自定义状态名、特殊文件名、复杂 JSON Schema，请在 work 写适配器，保持 case_id 和真实状态，按原约定校验后再更新 run.json 内相应哈希，保留适配前版本。
- story.json 的 facts 列出各事实的原文、计划落点与实测落点，slides 列出主张、页序、限制和下一页标题，calculations 记录操作数、舍入和结果。讲稿语速按约每秒 4 个汉字或 2.2 个英文词作粗略提示，题面指定语速时另行计时。演讲要留指图、解释轴和停顿时间。备注完全复读标题或页面须复查修正，近似重复和因果词用于提醒。review 数组请记录实际检查的对象和发现。
- 核对 checks.json 的 structure 和 render。前者从已存包回查真实关系、母版、原生文字、图表缓存、工作簿、图片和讲稿，后者来自实际导出。无 PyMuPDF 时 Poppler 模式减少几何检查。PDF 中可提取文字不代表字形可见。显式检查四角、窄列、下标、负号、图例、页脚和空白图。替换字体要记名。动画、分组、跳转、裁图语义、跨应用播放仍需在目标软件确认。

<a id="failure"></a>
## 异常与交付

- **材料缺失**。指出确切缺件、受影响页与可交付部分。模板丢失时不能冒称继承，原图缺失不编造曲线。**无法判断**。保留相互冲突的定位、待核字段和不确定性，区分“未报告”与“没有效应”。**执行失败**。保留失败步骤、错误与仍可打开的实际文件路径。导出工具缺失时不能把另绘的 PDF 当作演示稿导出件。
- 生成器将非空 exceptions、数字未绑定、页数或时间不合规、缺导出等记为 partial。遇到代码 1，先修正输入或计划重跑。无法恢复时仍在输出目录提交符合原契约的 result.json，缺失文件字段用契约认可的空值，注明原因、来源和剩余工作。不得把过期产物当成新稿。
- 保留源计划、证据映射、变更、预览和版本记录。若要求其他文件名或格式，以任务工单为准。仅在计划与输出目录分离、且该目录专用于当前案例时重建。


## 2.0 的复查与简写

- `flow.py read` 生成 lines.tsv。单个行号可直接放入 refs、calc.args、cell_refs 或 unit_ref，脚本按原始材料重新索引，展开为可定位原文。`"facts":{"a":{"line":"L0123456789","owner":"本文","kind":"result"}}` 将摘录绑定为 @a。跨行时使用 id 和 quote。若连续引文只改动已有空白，且规范化后唯一匹配，恢复原串并在 story 记录。禁止替换正负号或小数精度。
- `calc.subjects` 的两个名称按 args 顺序排列，可写 `[["长窗","Long window"],["短窗","Short window"]]`。`calc.metric` 可用指标名或别名数组。检查会比对部分中英方向句、否定、归属与摘要，不能证明所有翻译、因果、统计推断或多组交互。裁图可在 image 内加 `"landmarks":["Short window","Long window"]`。仅列选区内应当可取的原始文字。缺文字或标签有歧义时目视比对原图和裁取结果。
- 工单 constraints 中识别 title_pt、body_pt、inherit_template_sizes、footer（text、number、date）及 dynamic_slide_numbers。表格 block.header_color 可锁定模板要求的颜色。检查导出的可读性。旧讲稿仅剥离核实过的自动标记后检查科研数字。
- 入口 `flow.py read|draft|deliver|verify`。read 只编目，deliver 完整构建并复核。requirements.json 记录输入要求和回读依据，review.json 集中列出待修数字、需人工解释的条目和标题序列。语言信号只筛查明显不匹配。全源模式核查材料文件，并列出未映射行。逐段必留需另列 required 或 required_paths。运行目录仅放本轮产物，失败时原版本转存 work/history 并写入失败摘要，仍须按原契约补全可交付部分。带自定义 --plan 时 verify.py 传同一路径。仅复查历史快照时使用 verify.py --historical。

## 2.0.1-local 兼容性修复

若 case.json 用 order 或 workorder 等字段声明本地 JSON 路径，先按该路径解析。工单中的模板和原稿可使用相对输入路径或工单的同级文件名。必要时显式给出输入根目录相对路径。在原工单与计划存在冲突时先查明指向，不覆盖原件。自由文本要求逐项保留，由 Agent 读原稿并核实。

构建失败会保留当前契约的必要字段，未知路径使用 null，未知列表使用空数组，不伪造可用文件。若契约不允许缺失值，查看 run.json 的 issues，修正错误重建。无法交付时明确标注仍未满足的字段。检查器还不能把所有自然语言字段声明转换成严格类型。

实际执行时优先使用 flow.py deliver。若任务需要原位替换既有形状且保留目标模板样页，先核对是否可以用目标模板作为编辑基底。不要用重排逻辑覆盖锁定区域。若必须自编兼容脚本，逐项记录调用过的工具、尺寸、版式、字号、来源与实物导出检查，不能将只完成材料索引描述为通过整套复核。
