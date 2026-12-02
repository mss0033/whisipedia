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
  // --- F5-3: a long wiki article ----------------------------------------------------------------
  // Shaped like the English Wikipedia archive's Albert_Einstein as the API sends it (2026-11-28
  // sample: Parsoid sections, headings in div.mw-heading, the infobox BEFORE the lead, hidden
  // microformat dates whose style the API has already stripped, 72 mw-empty-elt), cut down.
  {
    source_id: 'wikipedia-en-zim',
    native_id: 'Albert_Einstein',
    title: 'Albert Einstein',
    kind: 'encyclopedia',
    lang: 'en',
    license: 'CC-BY-SA-4.0',
    url_native: 'https://en.wikipedia.org/wiki/Albert_Einstein',
    format: 'html',
    versions: [
      {
        revision: '1',
        timestamp: T,
        html: '<html><head><title>Albert Einstein</title></head>\n<body class="skin--responsive skin-vector mediawiki ltr sitedir-ltr mw-hide-empty-elt ns-0 page-Albert_Einstein">\n<div class="mw-page-container"><main id="content" class="mw-body">\n<header class="mw-body-header"><h1 id="firstHeading" class="firstHeading"><span class="mw-page-title-main">Albert Einstein</span></h1></header>\n<a id="top"></a>\n<div id="mw-content-text" class="mw-body-content mw-content-ltr" lang="en" dir="ltr"><div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr">\n<section data-mw-section-id="0" id="mwAQ"><span class="mw-empty-elt"></span>\n<span class="mw-empty-elt" typeof="mw:Transclusion" id="mwAw"></span><div role="note" class="hatnote navigation-not-searchable" id="mwBA">"Einstein" redirects here. For other uses, see <a rel="mw:WikiLink" href="./Einstein_(disambiguation)" title="Einstein (disambiguation)">Einstein (disambiguation)</a>.</div>\n<p class="mw-empty-elt" id="mwBg"><span typeof="mw:Nowiki mw:Transclusion" id="mwDQ"></span></p>\n<span class="mw-empty-elt" typeof="mw:Transclusion" id="mwEQ"></span><table class="infobox biography vcard"><tbody><tr><th colspan="2" class="infobox-above"><div class="fn">Albert Einstein</div></th></tr><tr><td colspan="2" class="infobox-image"><span class="mw-default-size" typeof="mw:File/Frameless"><img src="/v1/assets/wikipedia-en-zim/1/einstein.svg" alt="Einstein in 1947" width="220" height="280"></span><div class="infobox-caption">Einstein in 1947</div></td></tr><tr><th scope="row" class="infobox-label">Born</th><td class="infobox-data"><span>(<span class="bday">1879-03-14</span>)</span>14 March 1879<br><div class="birthplace"><a rel="mw:WikiLink" href="./Ulm" title="Ulm">Ulm</a>, Kingdom of Württemberg, German Empire</div></td></tr><tr><th scope="row" class="infobox-label">Died</th><td class="infobox-data">18 April 1955<span>(<span class="dday deathdate">1955-04-18</span>)</span> (aged 76)<br><div class="deathplace">Princeton, New Jersey, U.S.</div></td></tr><tr><th scope="row" class="infobox-label">Known for</th><td class="infobox-data"><div class="plainlist"><ul><li>General relativity</li><li>Special relativity</li><li>Photoelectric effect</li></ul></div></td></tr><tr><th scope="row" class="infobox-label">Awards</th><td class="infobox-data">Nobel Prize in Physics (1921)</td></tr></tbody></table>\n<p id="mwFA"><b>Albert Einstein</b> (14 March 1879 – 18 April 1955) was a German-born theoretical physicist best known for developing the theory of relativity. Einstein also made important contributions to quantum theory. His mass–energy equivalence formula, which arises from special relativity, has been called "the world\'s most famous equation". He received the 1921 Nobel Prize in Physics for his services to theoretical physics, and especially for his discovery of the law of the photoelectric effect.</p>\n<p id="mwFQ">Born in the German Empire, Einstein moved to Switzerland in 1895, forsaking his German citizenship the following year. In 1903, he secured a permanent position at the Swiss Patent Office in Bern. In 1905, he submitted a successful PhD dissertation to the University of Zurich.</p>\n<span class="mw-empty-elt" id="mwGA"></span></section>\n<section data-mw-section-id="1" id="mwqQ"><div class="mw-heading mw-heading2"><h2 id="Life_and_career">Life and career</h2></div>\n<section data-mw-section-id="2" id="mwqA"><div class="mw-heading mw-heading3"><h3 id="Childhood,_youth_and_education"><span id="Childhood.2C_youth_and_education" typeof="mw:FallbackId"></span>Childhood, youth and education</h3></div>\n<span class="mw-empty-elt" typeof="mw:Transclusion"></span><div role="note" class="hatnote navigation-not-searchable">See also: <a rel="mw:WikiLink" href="./Einstein_family" title="Einstein family">Einstein family</a></div>\n<p>Albert Einstein was born in Ulm, in the Kingdom of Württemberg in the German Empire, on 14 March 1879. His parents, secular Ashkenazi Jews, were Hermann Einstein, a salesman and engineer, and Pauline Koch. In 1880, the family moved to Munich\'s borough of Ludwigsvorstadt-Isarvorstadt.</p>\n<p>Einstein excelled at physics and mathematics from an early age, and soon acquired the mathematical expertise normally only found in a child several years his senior.</p></section>\n<section data-mw-section-id="3"><div class="mw-heading mw-heading3"><h3 id="Marriages,_relationships_and_children"><span id="Marriages.2C_relationships_and_children" typeof="mw:FallbackId"></span>Marriages, relationships and children</h3></div>\n<p>Correspondence between Einstein and Marić, discovered and published in 1987, revealed that in early 1902, while Marić was visiting her parents in Novi Sad, she gave birth to a daughter, Lieserl.</p></section>\n<section data-mw-section-id="4"><div class="mw-heading mw-heading3"><h3 id="Patent_office">Patent office</h3></div>\n<p>After graduating in 1900, Einstein spent almost two years searching for a teaching post. He acquired Swiss citizenship in February 1901, but was not conscripted for medical reasons.</p><p class="mw-empty-elt"></p></section></section>\n<section data-mw-section-id="5"><div class="mw-heading mw-heading2"><h2 id="Scientific_career">Scientific career</h2></div>\n<p>Throughout his life, Einstein published hundreds of books and articles. He published more than 300 scientific papers and 150 non-scientific ones.</p>\n<section data-mw-section-id="6"><div class="mw-heading mw-heading3"><h3 id="Special_relativity">Special relativity</h3></div>\n<p>Einstein\'s "Zur Elektrodynamik bewegter Körper" was received on 30 June 1905 and published 26 September of that same year. It reconciled conflicts between Maxwell\'s equations and the laws of Newtonian mechanics by introducing changes to the laws of mechanics.</p></section>\n<section data-mw-section-id="7"><div class="mw-heading mw-heading3"><h3 id="General_relativity">General relativity</h3></div>\n<p>General relativity is a theory of gravitation that was developed by Einstein between 1907 and 1915. According to it, the observed gravitational attraction between masses results from the warping of spacetime by those masses.</p></section></section>\n<section data-mw-section-id="8"><div class="mw-heading mw-heading2"><h2 id="Personal_views">Personal views</h2></div>\n<p>Einstein was a democratic socialist and a strong critic of capitalism. He spoke and wrote publicly about his political views.</p></section>\n<section data-mw-section-id="9"><div class="mw-heading mw-heading2"><h2 id="Legacy">Legacy</h2></div>\n<p>While travelling, Einstein wrote daily to his wife Elsa and adopted stepdaughters Margot and Ilse. The letters were included in the papers bequeathed to the Hebrew University of Jerusalem.</p></section>\n<section data-mw-section-id="10"><div class="mw-heading mw-heading2"><h2>See also</h2></div>\n<ul><li><a rel="mw:WikiLink" href="./Bern_Historical_Museum" title="Bern Historical Museum">Bern Historical Museum</a></li></ul></section>\n<div class="navbox-styles"><span class="mw-empty-elt"></span></div><div role="navigation" class="navbox" aria-labelledby="Albert_Einstein4327"><table class="nowraplinks navbox-inner"><tbody><tr><th scope="col" class="navbox-title" colspan="2"><div id="Albert_Einstein4327">Albert Einstein</div></th></tr><tr><td class="navbox-list"><ul><li><a href="./Annus_mirabilis_papers">Annus mirabilis papers</a></li></ul></td></tr></tbody></table></div>\n</div></div></main></div></body></html>\n',
      },
    ],
    links: [],
    entities: [],
  },
];
