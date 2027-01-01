# Agent Browser

الحالة: تنفيذ محلي بـPython وCLI وBackground Daemon، مع إجراءات الصفحات والملفات، وخزنة بيانات دخول مشفرة، وSecret Box، ومسار تسجيل دخول بمؤشر نجاح صريح، ومثبّت Skills. خيارات المتصفح `chrome` و`brave` و`chromium` و`firefox`؛ وجود المسار البرمجي لا يعني أنه اختُبر على كل منصة أو إصدار. اجتازت الرحلات المحلية اختبارات على Windows وBrave؛ لا توجد هنا دعوى تحقق أصلي على Linux أو macOS أو Firefox.

`Agent Browser` اسم عمل مؤقت. الأداة تخصص بروفايلًا للـAgent بدل استخدام المتصفح الشخصي أو إنشاء بروفايل مؤقت لكل أمر. البروفايل يحفظ حالة المواقع التي يسمح المتصفح والموقع بحفظها، لا ذاكرة الموديل أو تاريخ المحادثة. يمكن تشغيل Playwright وPuppeteer ببروفايلات مستمرة أيضًا؛ الهدف هنا تنظيم التشغيل والأسرار والتكامل في أداة محلية واحدة.

## التثبيت من المصدر المحلي

يلزم Python 3.11 أو أحدث مع `venv`. من نسخة محلية موثوقة من المشروع على Windows، في PowerShell:

```powershell
powershell -NoProfile -File .\install.ps1
.\.venv\Scripts\python.exe -m agent_browser --help
```

وعلى Linux أو macOS، يوجد مسار تثبيت محلي؛ هذا ليس إعلانًا باختباره أصليًا عليهما:

```sh
sh ./install.sh
./.venv/bin/python -m agent_browser --help
```

ينشئ السكربتان `.venv` داخل المشروع أو يعيدان استخدام البيئة المحلية المتوافقة، ويثبتان الحزمة المحلية في editable mode. قد ينزل pip حزم الاعتماد؛ لا يجلب السكربت مصدر المشروع، ولا يثبت متصفحًا، ولا يعدّل Skills أو إعدادات Agents تلقائيًا. لا تستخدم سكربت تثبيت بعيدًا منقولًا مباشرة إلى shell. لا تحتاج إلى تثبيت اعتماديات الاختبار لاستخدام الأداة.

يمكن استخدام `agent-browser` من البيئة المثبتة بدل `python -m agent_browser`. الأمثلة التالية لـPowerShell من فولدر المشروع؛ استخدم مسار المفسر الكامل الذي يطبعه المثبّت عند العمل من فولدر آخر.

### اختيار المتصفح

| `--browser` | مسار التشغيل والمتطلبات |
| --- | --- |
| `chrome` | الافتراضي؛ Chrome مثبت محليًا، عبر Patchright وبروفايل خاص بالـAgent. |
| `brave` | Brave مثبت محليًا، عبر Patchright؛ يحاول اكتشاف موضعه المعتاد، أو يقبل `--executable`. |
| `chromium` | Chromium الخاص بـPatchright، أو ملف تنفيذي متوافق محدد صراحة. تثبيت النسخة المرفقة قرار صريح: `python -m patchright install chromium` من البيئة نفسها. |
| `firefox` | مسار Camoufox الاختياري، وليس تشغيل Firefox الشخصي العادي. يلزم extra باسم `firefox` يثبت `camoufox==0.4.11` و`playwright==1.58.0`، ثم جلب Camoufox صراحة كما أدناه. |

```powershell
# اختياري فقط عند اختيار مسار Firefox/Camoufox
.\.venv\Scripts\python.exe -m pip install -e ".[firefox]"
.\.venv\Scripts\python.exe -m camoufox fetch
```

لا ينزّل بدء المتصفح ملفات متصفحات تلقائيًا. مسار Firefox يحتاج بيانات تثبيت Camoufox حتى مع `--executable`؛ يجب أن يشير الخيار إلى Camoufox متوافق، لا stock Firefox. على Linux قد تلزم مكتبات النظام وشاشة متاحة للوضع المرئي. هذه المتطلبات ليست دليل تحقق على المنصة. لا يضمن Patchright أو Camoufox تجاوز CAPTCHA أو عمل كل موقع.

## التشغيل والجلسة المشتركة

```powershell
.\.venv\Scripts\python.exe -m agent_browser start --browser brave --headed
.\.venv\Scripts\python.exe -m agent_browser open https://example.com --browser brave
.\.venv\Scripts\python.exe -m agent_browser status --browser brave
.\.venv\Scripts\python.exe -m agent_browser tabs --browser brave

# استبدل TAB_ID بالمعرف الفعلي من open أو tabs
.\.venv\Scripts\python.exe -m agent_browser open https://example.org --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser stop --browser brave
```

الـDaemon يملك المتصفح ويستمر بعد خروج عميل CLI. توجد جلسة مستقلة لكل نوع متصفح وجذر بيانات؛ تتشارك الأدوات التي تستخدم القيمتين نفسيهما السياق والتبويبات، وليست معزولة عن بعضها. معرّفات التبويبات صالحة داخل عمر المثيل فقط. قفل البروفايل يمنع مالكًا ثانيًا، وتسلسل الإجراءات يمنع تنفيذ إجراءات متعارضة في الوقت نفسه؛ لا يحوّل ذلك رحلة متعددة الأوامر إلى معاملة معزولة.

| الأمر | السلوك |
| --- | --- |
| `paths` | يعرض جذر البيانات والبروفايل وموضع runtime، دون إنشائها. |
| `start` | يبدأ Daemon أو يعيد استخدام مثيل متوافق. |
| `status` | يفحص الحالة دون تشغيل متصفح؛ يميز العامل والمتوقف والحالة غير الصالحة أو غير المستجيبة. |
| `open [URL]` | يبدأ الخدمة عند الحاجة، ثم ينشئ تبويبًا أو ينقل تبويب `--tab`. الافتراضي `about:blank`. |
| `tabs` | يعرض معرّفات التبويبات وروابط منقحة من خدمة عاملة. |
| `stop` | يغلق السياق ويحرر البروفايل وينظف حالة الاتصال قبل تأكيد النجاح؛ تكراره بعد التوقف آمن. |

المتصفح مرئي افتراضيًا؛ `--headless` يخفيه و`--headed` يطلب إظهاره. يقبل `start` و`open` خيار `--executable`. إذا كان مثيل يعمل بالفعل، لا يُغيّر وضعه أو ملفه التنفيذي ضمنيًا: يلزم إيقاف منظم ثم بدء جديد عند تغييرهما، وبعد تنسيق ذلك مع المستخدم وأي مهمة مشتركة. لا يوجد تحويل حي من headless إلى headed. إغلاق نافذة المتصفح ينهي جلسته؛ خروج CLI أو مقاطعته لا يعني إيقاف الـDaemon.

## إجراءات الصفحة والملفات

كل إجراء يحتاج خدمة عاملة و`--tab` فعليًا و`--browser` الموافق. هذه أمثلة تركيب، وليست selectors صالحة لكل موقع:

```powershell
.\.venv\Scripts\python.exe -m agent_browser snapshot --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser fill 'input[name=search]' 'public search terms' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser press 'input[name=search]' Enter --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser click 'button[type=submit]' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser select 'select[name=category]' books --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser check 'input[name=agree]' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser check 'input[name=agree]' --uncheck --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser wait '#results' --state visible --timeout 10000 --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser screenshot --full-page --tab TAB_ID --browser brave
```

توجد كذلك أوامر `back` و`forward` و`reload` و`close`، بالخيارات نفسها للتبويب والمتصفح. حالات `wait` هي `visible` و`hidden` و`attached` و`detached`؛ المهلة الافتراضية عشر ثوانٍ، وحد `wait` الأقصى ثلاثون ثانية. استخدم `--help` للأمر الفرعي لتفاصيل مدخلاته. لا يوجد أمر عام لتنفيذ JavaScript عشوائي.

`fill` للنص العام غير الحساس فقط، وليس للإيميل أو كلمات السر أو مراجعها. يرفض الحقول المعروفة كحقول دخول والمراجع المكتوبة كنص؛ لا يعني ذلك أنه يكتشف كل سر محتمل. `press` يقبل مفاتيح واختصارات مدعومة، لا نصوصًا أو أجزاء بيانات دخول.

```powershell
# استبدل المسار والـselector بقيم فعلية وافق المستخدم عليها
.\.venv\Scripts\python.exe -m agent_browser file upload 'input[type=file]' 'C:\approved\report.pdf' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser file download 'a.download' --tab TAB_ID --browser brave
```

الرفع يقبل ملفات محلية صريحة خارج مخزن Agent Browser الخاص، ولا يجيز رفعها دون تفويض المستخدم. التنزيل ينتظر حدث التنزيل ويحفظ ملفًا باسم مولد وامتداد `.bin` في `downloads`؛ لا يشغله ولا يعده آمنًا. تحفظ لقطات الشاشة المسموح بها في `artifacts` باسم مولد. تتضمن النتيجة مسار الملف، لا محتواه.

## Secret Box والخزنة

```powershell
.\.venv\Scripts\python.exe -m agent_browser secret capture https://example.com --browser brave
.\.venv\Scripts\python.exe -m agent_browser secret list --browser brave
# استبدل secret_REFERENCE بالمرجع المعتم الفعلي المعاد من الأداة
.\.venv\Scripts\python.exe -m agent_browser secret fill secret_REFERENCE --tab TAB_ID --email-selector 'input[name=email]' --password-selector 'input[type=password]' --browser brave
.\.venv\Scripts\python.exe -m agent_browser secret delete secret_REFERENCE --browser brave
```

- أوامر الأسرار تحتاج Daemon عاملًا. الالتقاط يحتاج متصفحًا مرئيًا، ويفتح واجهة منفصلة في سياق مؤقت غير مستمر، خارج قائمة تبويبات الـAgent.
- الواجهة **إنجليزية وLTR** بتصميم داكن: تعرض الموقع وحقلي `Email address` و`Password` وزر إظهار كلمة السر، مع `Save credentials` و`Cancel`. حفظ البيانات لا يسجل الدخول.
- يدخل المستخدم القيم بنفسه في Secret Box فقط، لا في الشات أو argv أو متغيرات البيئة. لا يقرأ الـAgent الواجهة أو رمزها ولا يملؤها آليًا. تعود حالة العملية والمرجع والموقع فقط؛ لا تعود القيم الخام.
- تحفظ الخزنة الإيميل وكلمة السر مشفرين بـFernet، ومفتاحها في OS keyring أصلي معتمد: Windows Credential Manager أو macOS Keychain أو Linux Secret Service. لا يوجد fallback نصي أو مفتاح بديل في ملف أو اعتماد تلقائي على keyring غير آمن. عند غياب الخدمة الآمنة أو المفتاح الصحيح تفشل العملية بدل إضعاف الحماية.
- الربط بـ**exact origin**: البروتوكول والمضيف والمنفذ بعد التطبيع؛ ليس بكل الدومينات الفرعية. `https://example.com` و`https://login.example.com` موقعان مختلفان، والمنفذ غير الافتراضي يغير الأصل. تقبل الأسرار HTTPS، وHTTP على loopback فقط للاستخدام المحلي. يحوّل الالتقاط URL إلى أصله دون المسار أو query أو fragment.
- `secret fill` يتحقق من أصل الصفحة ووجهة النموذج قبل التعبئة. يملأ الحقول داخليًا ولا يضغط إرسالًا. الموقع المقصود يستقبل بيانات دخوله كالمعتاد؛ الحماية هنا من كشفها للموديل، لا إخفائها عن موقع تسجيل الدخول.
- `secret list` يعرض مراجع ومواقع فقط. `secret delete` يحذف السجل، لا cookies الموقع أو جلسته ولا سياسة حجب المخرجات؛ لا يوجد تعديل مباشر للسجل: التقط بديلًا واحذف المرجع القديم عند الحاجة.

نافذة الالتقاط وخادمها مؤقتان؛ المهلة الافتراضية 180 ثانية. الإلغاء أو انتهاء المهلة قبل بدء الحفظ لا يحفظ إدخالًا جديدًا. **إذا بدأ الحفظ في OS keyring بالفعل، فقد تتجاوز العملية المهلة أو إغلاق النافذة؛ تنتظر الأداة نتيجته ولا تتخلى عنه في الخلفية.** لا تعدّ مهلة الواجهة أو انقطاع العميل دليلًا على عدم الحفظ، ولا تكرر الالتقاط قبل فحص النتيجة والمراجع المتاحة. تفاصيل الخزنة القديمة لا تُحذف عند إلغاء إدخال جديد.

## تسجيل الدخول بمؤشر نجاح

عندما تكون selectors الحقول والإرسال ومؤشر الحساب المسجل معروفة من الصفحة الفعلية أو من المستخدم:

```powershell
.\.venv\Scripts\python.exe -m agent_browser login --tab TAB_ID --email-selector 'input[name=email]' --password-selector 'input[type=password]' --submit-selector 'button[type=submit]' --success-selector '[data-testid=account-menu]' --browser brave
```

هذه selectors توضيحية فقط. مؤشر النجاح يجب أن يدل بوضوح على حالة الحساب المسجل، لا `body` أو عنصر يظهر للزائر أيضًا. لا تخمّن مؤشرًا لتجاوز التحقق.

يفحص `login` المؤشر أولًا ويعيد `already_signed_in` إن كان ظاهرًا. وإلا يعيد استخدام المرجع الوحيد للأصل الحالي، أو يطلب `--ref` عند وجود أكثر من سجل، أو يفتح Secret Box عند عدم وجود سجل. يملأ البيانات داخليًا ويضغط الإرسال ثم ينتظر مؤشر النجاح حتى عشر ثوانٍ. `signed_in` يعني رصد هذا المؤشر؛ `login_not_completed` مع `needs_user` يعني أن النجاح لم يُرصد، لا تشخيص السبب. الإلغاء أو انتهاء الالتقاط يعادان كحالة غير مكتملة أيضًا. نجاح `open` أو `secret fill` ليس نجاح دخول.

MFA وpasskeys وCAPTCHA للمستخدم وحده في المتصفح المرئي. لا تطلب رموز التحقق في الشات، ولا تحل أو تتجاوز التحديات، ولا تكرر بيانات مرفوضة بلا حد. إعادة الدخول ليست مراقبًا خلفيًا للمواقع: يطلب الـAgent رحلة `login` عند الحاجة وبالتفويض المناسب.

## المخرجات والحدود الأمنية

نتائج التشغيل JSON، وأخطاء التشغيل إلى stderr مع رمز خروج غير صفري. افحص الحدث والحالة داخل النتيجة أيضًا: `needs_user` ليس نجاح دخول ولو انتهى أمر CLI دون خطأ تقني. المساعدة وأخطاء تحليل الوسائط تتبع واجهة argparse.

تُنقّح المخرجات من القيم المعروفة وأنماط حساسة شائعة؛ الروابط المعادة لا تتضمن userinfo أو query أو fragment. `snapshot` عرض محدود لعناصر ظاهرة دون قيم التحرير، وليس dump كاملًا للـDOM. قبل استخدام الأسرار، تخفي لقطات الشاشة حقول الإدخال؛ هذا ليس ضمانًا لاكتشاف كل معلومة حساسة.

بعد حفظ أو تعبئة بيانات دخول، تصبح `snapshot` و`screenshot` محظورتين للسياق المشترك، لا للتبويب وحده. يؤثر تحميل أسرار محفوظة أيضًا في إتاحة هذه المخرجات. تُحفظ علامة الحساسية لتستمر بعد إعادة التشغيل وحذف المرجع؛ لا تعد التشغيل أو تمسح ملفات الحماية أو تستخدم عميلًا آخر أو تصوير النظام للالتفاف عليها. استخدم مشاهدة المستخدم للمتصفح ونتائج الأفعال ومؤشر النجاح المحدد. التنقيح ليس ضمانًا لإخفاء كل سر مجهول أو معلومة يعرضها الموقع، ولا بديلًا عن عزل نظام التشغيل.

## البيانات والاتصال المحلي

جذر Windows الافتراضي `%LOCALAPPDATA%\AgentBrowser`. على الأنظمة الأخرى تختار الأداة مجلد بيانات المستخدم عبر platformdirs؛ اعتمد على `paths` للمسار الفعلي. يغير `AGENT_BROWSER_HOME` الجذر. يلزم الجذر ونوع المتصفح نفسيهما لتشارك الجلسة:

- `profiles/<browser>`: بروفايل مستقل لكل اختيار، بما فيه cookies وبيانات الموقع.
- `runtime/<browser>`: حالة الاتصال المؤقتة وأقفال إدارة التشغيل.
- `vault/credentials.fernet`: الخزنة المشفرة المشتركة داخل جذر البيانات، لا داخل كود المشروع.
- `artifacts` و`downloads`: الملفات الناتجة؛ قد تحتوي محتوى حساسًا.

**تشفير الخزنة لا يشفر بروفايل المتصفح.** ملفات cookies وبيانات الموقع قد تتيح دخولًا لحساباتك؛ تعامل مع جذر البيانات كله كبيانات حساسة. لا تضعه في Git أو الكود أو فولدر متزامن أو مشترك، ولا توجهه إلى بروفايلك الشخصي. نقل ملف الخزنة وحده ليس نسخة احتياطية قابلة للفتح: المفتاح في keyring ومرتبط بجذر التخزين، وفقده لا يبرر استبداله بمفتاح جديد على بيانات قديمة.

الاتصال الداخلي HTTP على `127.0.0.1` ومنفذ عشوائي مع Bearer Token خاص بالمثيل في ملف محمي للمستخدم، لا في argv أو مخرجات CLI. توجد قيود Host وOrigin والمصادقة وإصدار البروتوكول وحجم الطلب؛ لا CORS أو API عامة أو سجلات وصول HTTP. Secret Box خادم منفصل قصير العمر بقيود أصل ورمز أحادي الاستخدام وCSP ومنع التخزين المؤقت والطلبات الخارجية. localhost وحده ليس ضمان الأمان.

هذه الحماية لا تعزل الأداة عن برنامج خبيث يعمل بحساب المستخدم نفسه أو مسؤول النظام. لا تحذف أقفال البروفايل ولا تقتل PID محفوظًا لمعالجة تعطل؛ افحص الجلسة الحالية. التشغيل يرفض فتح منافس لبروفايل مشغول لا يستجيب صاحبه.

## تثبيت تعليمات الـAgents

```powershell
# اختر مشروعًا موجودًا تريد أن يكتشف أدواته الـSkill
.\.venv\Scripts\python.exe -m agent_browser install-skills all --project 'C:\path\to\your-project'
```

يمكن استبدال `all` بـ`claude` أو `codex` أو `opencode` أو `omp`. عند حذف `--project` يُستخدم فولدر العمل الحالي، لا مجلد المستخدم تلقائيًا.

| الأداة | المسار داخل المشروع المختار |
| --- | --- |
| Claude Code | `.claude/skills/agent-browser/SKILL.md` |
| Codex وomp | `.agents/skills/agent-browser/SKILL.md`؛ ملف مشترك واحد. |
| OpenCode | `.opencode/skills/agent-browser/SKILL.md` |

يربط المثبّت التعليمات بمفسر Python الفعلي وبصياغة shell المناسبة، ويفحص الوجهات قبل الكتابة. يترك المحتوى المطابق كما هو، ويرفض استبدال ملف معدل أو مسار مرتبط. لا يعدّل إعدادات Agents أو يوافق على صلاحيات التنفيذ. أعد تحميل الأداة عند الحاجة؛ في omp يلزم تفعيل مزود Agents project skills، ثم `skill://agent-browser` أو `/skill:agent-browser` حيث تدعمه الواجهة. إن عُطل الاكتشاف، اطلب صراحة قراءة ملف الـSkill المثبت. نقل البيئة أو حذفها يحتاج إعادة توليد التعليمات مع الحفاظ على تعديلاتك؛ الـSkill تعليمات وليست متصفحًا أو ذاكرة مشتركة. MCP غير منفذ، ولا يلزم للتكامل الحالي.

## حالة التحقق

اجتازت اختبارات Windows وBrave المحلية مشاركة الـDaemon، وتزامن الأوامر، والإغلاق اليدوي، واستمرار cookies وlocalStorage لموقعين بعد إعادة التشغيل، وإجراءات الصفحات والملفات. اختبر مسار متكامل Secret Box المعزولة بالإنجليزية وLTR عند عرض 480 و375 بكسل، وحفظ بيانات اصطناعية مشفرة، وتسجيل الدخول وإعادة استخدام المرجع، ورفض الموقع المختلف، وحجب المخرجات الحساسة. آخر تشغيل مركّز للخزنة والمسار المتكامل: **111 passed, 4 skipped**؛ التخطي لحالات روابط رمزية غير متاحة بصلاحيات البيئة. اختبارات الخزنة تستخدم مفتاحًا محقونًا؛ خدمة keyring الأصلية ليست مثبتة باختبار تكاملي هنا.

فتح ملف `secret_box.html` مباشرة يتيح معاينة الكتابة ببيانات تجريبية فقط؛ لا يحفظها ولا يشفرها. للحفظ الحقيقي استخدم `secret capture` لفتح جلسة مصرح لها. إعادة تحميل نافذة الجلسة تتطلب فتح جلسة جديدة. لا تُنسب نتائج تحقق أصلية إلى Linux أو macOS أو Firefox. لا تثبت جلسة اختبار محلية صلاحية جلسات كل المواقع أو توافق كل Agent.

## فهرس الوثائق

- [الرؤية والمتطلبات](VISION.md)
- [رحلات الاستخدام](USER-FLOWS.md)
- [القرارات والمسائل المعلقة](DECISIONS.md)
