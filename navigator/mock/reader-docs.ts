/**
 * Documents whose lines are their structure (trawl 2026-11-10, F5-1), shaped as the library stores
 * them: copied 2026-11-28 from the refined text of the real documents (a Persian ghazal, an English
 * song as first refined and as a re-refine stores it, a Hebrew poem from a double-spaced dump, an
 * Act, a drug label, a health topic in Spanish), cut short. Then the pages of the later reader
 * batches, shaped like the API's answers for the real pages. Served by address only: none is in the
 * search, Random or What's New fixtures.
 */
import type { FixtureDoc } from './data.ts';

const T = '2026-10-28T00:00:00Z';

export const READER_DOCS: FixtureDoc[] = [
  {
    source_id: 'ganjoor-persian-poetry',
    native_id: 'ganjoor:ganjoor-db/saeb/divan-saeb/ghazalkasa/sh118',
    title: 'غزل شمارهٔ ۱۱۸، دیوان اشعار، غزلیات (صائب)',
    kind: 'other',
    lang: 'fa',
    license: 'LicenseRef-PD-classical-texts',
    url_native: 'https://ganjoor.net/saeb/divan-saeb/ghazalkasa/sh118',
    format: 'text',
    text_layout: 'verse',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'غوطه در گُل داده بود اندیشهٔ دنیا مرا\nنالهٔ نی شد دلیلِ عالمِ بالا مرا\n\nگر‌چه چون حلاج مُهرِ خامشی بر لب زدم\nزورِ مِی‌ برداشت آخر پنبه از مینا مرا\n\nاز سیاهی خضر می‌آرد گلیمِ خود برون\nنیست بر خاطر غبار از ظلمتِ سودا مرا\n\nبود از بس بر دل من دیدنِ مردم گران\nشد سبک در دیده کوهِ قاف چون عنقا مرا\n\nمهرهٔ گهوارهٔ من بود از عقدِ سخن\nمنّتِ گویایی از کس نیست چون عیسیٰ مرا\n\nحسنِ عالمگیر را هرجا که جویی حاضرست\nهر غباری محملِ لیلی است زین صحرا مرا\n\nبا کمالِ قُرب، از پاسِ ادب خون می‌خورم\nپنجهٔ خشکی است چون مرجان از این دریا مرا\n\nنیست مانع بحر را گرداب از جوش و خروش\nمُهرِ خاموشی چه سازد با لبِ گویا مرا\n\nنیست چون آتش مرا اندیشه از زخمِ زبان\nمی‌شود بال و پرِ پرواز، خارِ پا مرا\n\nچون الف در بِسم گردد محو، باقی می‌شود\nعمرِ کوته جاودان شد زان قدِ رعنا مرا\n\nدر سرانجام اقامت نیستم چون غافلان\nتوشهٔ راهی است صائب چشم از دنیا مرا',
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'ecpa-poetry',
    native_id: 'ecpa:bao18-w0300/bao18-w0300',
    title: 'SONG. (Amelia Opie (née Alderson))',
    kind: 'other',
    lang: 'en',
    license: 'CC-BY-SA-4.0',
    url_native: 'https://www.eighteenthcenturypoetry.org/works/bao18-w0300.shtml',
    format: 'text',
    text_layout: 'verse',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'SONG.\n\nWHILE many a fond and blooming maid\n\nAttempts thy heart to gain;\n\nAnd, by thy fatal smile betrayed,\n\nThinks not she strives in vain:\n\nWhile in those eyes of tender blue\n\nThey answering passion see,\n\nAnd in thy sweet expression view\n\nThe charm that conquered me: ....\n\nI still should scorn their winning art,\n\nAnd be, my Henry, blest,\n\nIf thou wouldst give that precious heart\n\nTo her who loves thee best.',
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'ecpa-poetry',
    native_id: 'ecpa:bao18-w0300/refined-again',
    title: 'SONG. (Amelia Opie (née Alderson)) — as refined again',
    kind: 'other',
    lang: 'en',
    license: 'CC-BY-SA-4.0',
    url_native: 'https://www.eighteenthcenturypoetry.org/works/bao18-w0300.shtml',
    format: 'text',
    text_layout: 'verse',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'SONG.\n\nWHILE many a fond and blooming maid\nAttempts thy heart to gain;\nAnd, by thy fatal smile betrayed,\nThinks not she strives in vain:\n\nWhile in those eyes of tender blue\nThey answering passion see,\nAnd in thy sweet expression view\nThe charm that conquered me: ....\n\nI still should scorn their winning art,\nAnd be, my Henry, blest,\nIf thou wouldst give that precious heart\nTo her who loves thee best.',
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'benyehuda-hebrew',
    native_id: 'benyehuda:projectbenyehuda-public_domain_dump/m4339',
    title: 'כָּאן עַל פְּנֵי הָאֲדָמָה (רחל בלובשטיין)',
    kind: 'other',
    lang: 'he',
    license: 'LicenseRef-PD-dump',
    url_native: 'https://benyehuda.org/read/4339',
    format: 'text',
    text_layout: 'verse',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'כאן על פני האדמה\n\t\n\n\n\nלמ. ב.\n\n\n\n\nכאן על פני אדמה – לא בעבים, מעל –\n\nעל פני אדמה הקרובה, האם;\n\nלהעצב בעצבה ולגיל בגילה הדל\n\nהיודע כל כך לנחם.\n\nלא ערפלי מחר – היום המומש ביד,\n\nהיום המוצק, החם, האיתן:\n\nלרוות את היום הזה, הקצר, האחד,\n\nעל פני אדמתנו כאן.\n\nבטרם אתא הליל – בואו, בואו הכל!\n\nמאמץ מאחד, עקשני וער\n\nשל אלף זרועות. האמנם יבצר לגל\n\nאת האבן מפי הבאר?\n\n\n  \n\nתל-אביב, תרפ"ז\n\n\n\n\n\n\nאת הטקסט[ים] לעיל הפיקו מתנדבי פרויקט בן־יהודה באינטרנט.  הכל זמין תמיד בכתובת הבאה:https://benyehuda.org/read/4339',
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'legislation-gov-uk',
    native_id: 'uk-leg:ukcm-2025-2',
    title: 'Church Funds Investment Measure 2025',
    kind: 'law',
    lang: 'en',
    license: 'OGL-UK-3.0',
    url_native: 'https://www.legislation.gov.uk/ukcm/2025/2/data.html',
    format: 'text',
    text_layout: 'lines',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'Church Funds Investment Measure 2025\nIssuer: The National Archives (legislation.gov.uk)\nPublication: ukcm-2025/2\n\nChurch Funds Investment Measure 2025\n2025 No. 2\nA Measure of the General Synod of the Church of England to make provision enabling the transfer of the assets of certain funds connected with the Church of England.\n[3rd April 2025]\n1Scheme to transfer assets of certain Church funds\n(1)\nThe trustee of a CBF Church of England Fund may make a scheme for the transfer of the assets of that fund to a charity authorised investment fund established for that purpose.\n(2)\nA “CBF Church of England Fund” is a fund to which the Church Funds Investment Measure 1958 applies known by one of the following names—\n(a)\nthe CBF Church of England Investment Fund;\n(b)\nthe CBF Church of England Short Duration Bond Fund;\n(c)\nthe CBF Church of England Deposit Fund;\n(d)\nthe CBF Church of England Property Fund;\n(e)\nthe CBF Church of England UK Equity Fund;\n(f)\nthe CBF Church of England Global Equity Fund.\n(3)\nA scheme under this section may include supplementary, incidental, consequential, transitional or saving provision and may in particular make provision for—\n(a)\nthe dissolution of the fund the assets of which are being transferred;\n(b)\nthe retention of assets of the fund to meet its liabilities;\n(c)\nthe payment of fees and expenses.\n(4)\n“Charity authorised investment fund” means a fund which is—\n(a)\nan authorised fund, and\n(b)\nestablished under a common investment scheme under section 96 of the Charities Act 2011.\n(5)\nIn subsection (4)(a), “authorised fund” means a fund the property of which is—\n(a)\nheld under a unit trust scheme authorised by an order under section 243 of the Financial Services and Markets Act 2000,\n(b)\nheld under a contractual scheme authorised by an order under section 261D(1) of that Act, or\n(c)\nsubject to a collective investment scheme constituted by an open-ended investment company in respect of which an authorisation order is in force under regulations made under section 262 of that Act.\n2Short title, commencement and extent\n(1)\nThis Measure may be cited as the Church Funds Investment Measure 2025.\n(2)',
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'dailymed',
    native_id: '8fc65767-1783-4f7f-8680-9e43ba4d5481',
    title: "Ibuprofen (ibuprofen 200mg), tablet, film coated — Lil' Drug Store Products, Inc.",
    kind: 'medicine',
    lang: 'en',
    license: 'LicenseRef-US-Gov-PD',
    url_native:
      'https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=8fc65767-1783-4f7f-8680-9e43ba4d5481',
    format: 'text',
    text_layout: 'lines',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: "Human otc drug label. Ibuprofen (ibuprofen 200mg)\nLabeler: Lil' Drug Store Products, Inc.; Effective 2024-06-19; version 8\n\nDrug Facts\n\nACTIVE INGREDIENT (IN EACH TABLET)\nIbuprofen 200 mg (NSAID 1 nonsteroidal anti-inflammatory drug)\n\nPURPOSE\nPain reliever/Fever reducer\n\nUSES\ntemporarily relieves minor aches and pains due to:\nheadache\ntoothache\nbackache\nmenstrual cramps\nthe common cold\nmuscular aches\nminor pain of arthritis\ntemporarily reduces fever\n\nWARNINGS\nAllergy alert\nIbuprofen may cause a severe allergic reaction, especially in people allergic to aspirin. Symptoms may include:\nhives\nfacial swelling\nasthma (wheezing)\nshock\nskin reddening\nrash\nblisters\nIf an allergic reaction occurs, stop use and seek medical help right away.\nStomach bleeding warning\nThis product contains an NSAID, which may cause severe stomach bleeding. The chance is higher if you:\nare age 60 or older\nhave had stomach ulcers or bleeding problems\ntake a blood thinning (anticoagulant) or steroid drug\ntake other drugs containing prescription or nonprescription NSAIDs (aspirin, ibuprofen, naproxen, or others)\nhave 3 or more alcoholic drinks every day while using this product\ntake more or for a longer time than directed\nHeart attack and stroke warning\nNSAIDs, except aspirin, increase the risk of heart attack, heart failure, and stroke. These can be fatal. The risk is higher if you use more than directed or for longer than directed.\nDo not use\nif you have ever had an allergic reaction to any other pain reliever/fever reducer\nright before or after heart surgery\nAsk a doctor before use if\nthe stomach bleeding warning applies to you\nyou have problems or serious side effects from taking pain relievers or fever reducers\nyou have a history of stomach problems, such as heartburn\nyou have high blood pressure, heart disease, liver cirrhosis, kidney disease, asthma or had a stroke\nyou are taking a diuretic\nAsk a doctor or pharmacist before use if you are\nunder a doctor's care for any serious condition",
      },
    ],
    links: [],
    entities: [],
  },
  {
    source_id: 'medlineplus',
    native_id: 'medlineplus:MPLUS_TOPICS/topic/2252',
    title: 'Terapia hormonal para la menopausia',
    kind: 'medicine',
    lang: 'es',
    license: 'LicenseRef-US-Gov-PD',
    url_native: 'https://medlineplus.gov/spanish/hormonetherapyformenopause.html',
    format: 'text',
    text_layout: 'lines',
    versions: [
      {
        revision: '1',
        timestamp: T,
        text: 'Terapia hormonal para la menopausia\n\nTambién llamado: THM, TRE, TRH, Terapia de reemplazo de estrógenos, Terapia de reemplazo hormonal\n\n¿Qué es la terapia hormonal para la menopausia?\nLa menopausia es la etapa en la vida de la mujer en la que ella deja de tener la menstruación. Es una parte normal del envejecimiento. Durante la menopausia, el cuerpo produce cantidades muy inferiores de las hormonas estrógeno y progesterona.\nLa terapia hormonal para la menopausia consiste en tomar estrógeno, con o sin progesterona (o una hormona similar llamada progestina). El objetivo es reemplazar algunas hormonas que el cuerpo ya no produce y ayudar a aliviar los síntomas menopáusicos.\n¿Qué trata la terapia hormonal para la menopausia?\nEn los años previos a la menopausia y durante ésta, los niveles de hormonas pueden subir y bajar. Estos cambios pueden causar síntomas en algunas mujeres que pueden ser leves y desaparecer por sí mismos. Para otras, los síntomas pueden ser más severos y afectan su vida cotidiana.\nLos niveles bajos de hormonas durante la menopausia pueden causar síntomas como:\nAcaloramientos repentinos\nSudores nocturnos\nCambios de humor\nResequedad vaginal\nDolor durante las relaciones sexuales\nLa terapia hormonal puede ayudar a aliviar estos síntomas y también podría ayudar a protegerle frente a la osteoporosis.\n¿Quién no debería recibir terapia hormonal para la menopausia?\nLa terapia hormonal no es la solución para todas las personas. Usted no debería recibir terapia hormonal si:\nEstá embarazada o piensa que puede estarlo\nTiene sangrado vaginal sin causa\nHa tenido ciertos tipos de cáncer\nHa tenido un accidente cerebrovascular o ataque cardíaco\nHa tenido coágulos de sangre\nTiene enfermedad hepática',
      },
    ],
    links: [],
    entities: [],
  },
  // --- F5-2: pages that write TeX between dollar signs, and one that names prices -----------------
  // ProofWiki's Pythagoras's Theorem as the API sends it (2026-11-28 sample, cut down): the MathJax
  // configuration with its Macros table is in the page, the formulas are bare text in <p> and <dd>.
  {
    source_id: 'kiwix-proofwiki-org-en-all',
    native_id: "Pythagoras's_Theorem",
    title: "Pythagoras's Theorem",
    kind: 'papers',
    lang: 'en',
    license: 'CC-BY-SA-3.0',
    url_native: "https://proofwiki.org/wiki/Pythagoras's_Theorem",
    format: 'html',
    math: 'dollars',
    versions: [
      {
        revision: '1',
        timestamp: T,
        html: '<html><head><title>Pythagoras\'s Theorem</title>\n<script type="text/x-mathjax-config">\n\nMathJax.Ajax.config.path["Contrib"] = "./_mathjax_/MathJaxExtensions/legacy";\n\nMathJax.Hub.Config({\n    extensions: ["tex2jax.js"],\n    jax: ["input/TeX", "output/HTML-CSS"],\n    tex2jax: {\n        inlineMath: [ [\'$\',\'$\'], ["\\\\(","\\\\)"] ],\n        displayMath: [ [\'$$\',\'$$\'], ["\\\\[","\\\\]"] ],\n        processEscapes: false,\n        element: "content",\n        skipTags: ["script","noscript","style","textarea","code", "pre"]\n    },\n    TeX: {\n      extensions: [ "AMSmath.js", "AMSsymbols.js" ],\n      Macros: {\n        /* Wikipedia compatibility: these macros are used on Wikipedia */\n        empty: \'\\\\varnothing\',    /* ProofWiki preference for this symbol */\n        P: \'\\\\unicode{xb6}\',\n        Alpha: \'\\\\unicode{x391}\',\n        bsalpha: \'\\\\boldsymbol \\\\alpha\',\n        paren: [\'\\\\left ( {#1} \\\\right )\', 1],\n        ds: \'\\\\displaystyle\',\n        size: [\'\\\\left \\\\vert {#1} \\\\right \\\\vert\', 1],\n        R: \'\\\\mathbb R\'\n      }\n    }\n});\n</script>\n<script src="./_mathjax_/MathJax.js"></script></head>\n<body><div id="content"><h1 id="firstHeading">Pythagoras\'s Theorem</h1>\n<h2><span class="mw-headline" id="Theorem">Theorem</span></h2>\n<p>Let $\\triangle ABC$ be a <a href="./Definition:Right_Triangle" title="Definition:Right Triangle">right triangle</a> with $c$ as the <a href="./Definition:Hypotenuse" title="Definition:Hypotenuse">hypotenuse</a>.\n</p><p>Then:\n</p>\n<dl><dd>$a^2 + b^2 = c^2$</dd></dl>\n<h2><span class="mw-headline" id="Proof_1">Proof 1</span></h2>\n<p>Consider a <a href="./Definition:Square_(Geometry)" title="Definition:Square (Geometry)">square</a> of side $a + b$. Specifically, we can add up the $4$ triangles and the inner square:\n</p>\n<dl><dd>$\\ds \\paren {a + b}^2 = 4 \\paren {\\frac 1 2 a b} + c^2$</dd></dl>\n<p>and so, for all $a, b \\in \\R$ with $\\size a \\ne \\empty$, the result follows. In display form:</p>\n<p>$$\\sum_{k \\mathop = 1}^n k = \\frac {n \\paren {n + 1} } 2$$</p>\n<h2><span class="mw-headline" id="Historical_Note">Historical Note</span></h2>\n<p>A printed copy of the <i>Elements</i> costs $5 and $10 buys the bound edition; neither price is a formula. The symbol $\\P$ marks a paragraph, and <code>$a^2$</code> is how the page writes a square.\n</p>\n<pre>$a^2 + b^2$ is typed between dollar signs</pre>\n</div></body></html>',
      },
    ],
    links: [],
    entities: [],
  },
  // A money question from the same Stack Exchange source: no flag (its book is not a mathematical
  // one), so its dollar signs are prices, even where two of them happen to enclose a letter.
  {
    source_id: 'stackexchange',
    native_id:
      'money.stackexchange.com_en_all/questions/78862/cost-of-carrying-precious-metals-in-portfolio',
    title: 'Cost of carrying precious metals in portfolio',
    kind: 'qa',
    lang: 'en',
    license: 'CC-BY-SA-4.0',
    url_native: 'https://money.stackexchange.com/questions/78862',
    format: 'html',
    versions: [
      {
        revision: '1',
        timestamp: T,
        html: '<html><head><title>Cost of carrying precious metals in portfolio</title></head><body>\n<div id="question"><h1>Cost of carrying precious metals in portfolio</h1>\n<p>The website I was trying to buy from offered 0.01% monthly storage fee (min. $4 including insurance). To a retail investor that seems crazy high.</p>\n<p>That is .40%/yr. The $4 min changes the math, but once he\'s over $12K or so in value, his deal is better; for x between $a$ and $b$ nothing is typeset here.</p></div></body></html>',
      },
    ],
    links: [],
    entities: [],
  },
];
