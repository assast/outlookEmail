// 拦截邮件 HTML 中的远程图片与样式资源（「不加载邮件中的远程图片」开关）。
// 地址判定与 CSS 处理改写自 dreamhunter2333/cloudflare_temp_email
// frontend/src/utils/remote-content-policy.js，原许可证如下：
//
// MIT License
//
// Copyright (c) 2023 Dream Hunter
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
//
// browser-extension/remote-content-policy.js 是本文件的逐字节副本，改动需同步，测试会校验。
(function (root) {
    // 1x1 透明 GIF，替换 CSS 里被拦的 url()。参考实现里的 ...AAIBTAA7 画的是不透明白色像素，
    // 平铺后会盖住元素的 background-color，这里用像素为透明色的 ...AAIBRAA7。
    const TRANSPARENT_PIXEL = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

    // 浏览器会据此自动发请求的属性。<a>/<area> 的链接是点击才跳转，原样保留。
    const URL_ATTRIBUTES = ['src', 'srcset', 'imagesrcset', 'href', 'xlink:href', 'poster', 'background', 'data'];
    // 这些元素把 data: 当文档、样式表或基址用，不是图片；data:image/ 只对图片放行。
    const DOCUMENT_EMBEDS = new Set(['iframe', 'frame', 'object', 'embed', 'link', 'base']);
    const HTML_NS = 'http://www.w3.org/1999/xhtml';

    // 只是兜底，主手段是改写 HTML：srcdoc 场景下各浏览器对 meta CSP 的支持不保证一致。
    // 改写层没覆盖到的写法（浏览器以后新增的 CSS 语法、信任模式的解析差异等）靠这条 CSP 拦住。
    const BLOCKING_CSP_META = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        + 'img-src \'self\' data: blob: cid:; media-src \'self\' data: blob:; '
        + 'style-src \'self\' \'unsafe-inline\'; font-src \'self\' data:">';

    // @import 也接受裸字符串，`@import "https://..."` 不经 url() 也会发请求。
    const CSS_FETCHES = /url\(|image-set|image\(|cross-fade|element\(|@import|\bsrc\(/i;
    // CSS 字符串遇到未转义的换行就结束（bad-string），所以字符类里排除换行。
    const CSS_STRING = String.raw`"(?:[^"\\\n\r\f]|\\[\s\S])*"|'(?:[^'\\\n\r\f]|\\[\s\S])*'`;
    // 字符串外的反斜杠转义（`\'`、`\/*`）是普通字符，要最先消费掉；注释其次，否则注释里的引号会把后面真实的 url( 吞进「字符串」。
    const CSS_TOKEN = new RegExp(String.raw`\\[\s\S]|/\*[\s\S]*?\*/|url\(\s*(${CSS_STRING}|(?:[^'"()\s\\]|\\[^\n])*)\s*\)|(${CSS_STRING})`, 'gi');
    // 记录括号层级和语句边界：裸字符串只在资源函数参数里、或紧跟 @import 时才是资源地址。
    const CSS_STRUCTURE = /(?:-webkit-)?(?:image-set|cross-fade)\(|\b(?:image|src|var|env|attr|if|type)\(|--[^\s(){}[\];:,'"]*\(|[(){};]/gi;
    const CSS_RESOURCE_OPEN = /^(?:(?:-webkit-)?(?:image-set|cross-fade)|image|src)\($/i;
    // 代入类函数：var/env/attr/if，以及 @function 定义的 --名字()
    const CSS_INDIRECT_OPEN = /^(?:var|env|attr|if)\($|^--[^\s(){}[\];:,'"]*\($/i;
    const CSS_ESCAPE = /\\([0-9a-f]{1,6})[ \t\r\n\f]?|\\([^\r\n\f0-9a-f])/gi;
    const CSS_ESCAPED_IDENTIFIER = /@?(?:[-_a-z0-9]|\\(?:[0-9a-f]{1,6}[ \t\r\n\f]?|[^\r\n\f0-9a-f]))+/gi;
    const CSS_FETCH_IDENTIFIERS = new Set([
        'url', 'image-set', '-webkit-image-set', 'image', 'cross-fade',
        '-webkit-cross-fade', 'element', '-moz-element', '@import', 'src', 'var', 'env', 'attr', 'if',
    ]);

    function decodeCssEscapes(value) {
        return value.replace(CSS_ESCAPE, (_match, hex, escaped) => {
            if (!hex) return escaped;
            const codePoint = Number.parseInt(hex, 16);
            if (codePoint === 0 || codePoint > 0x10FFFF || (codePoint >= 0xD800 && codePoint <= 0xDFFF)) {
                return '\uFFFD';
            }
            return String.fromCodePoint(codePoint);
        });
    }

    // `u\72l(` 这类转义写法先还原成 url(，否则下面的正则认不出来。
    function normalizeCssFetchIdentifiers(value) {
        return value.replace(CSS_ESCAPED_IDENTIFIER, (identifier) => {
            if (!identifier.includes('\\')) return identifier;
            const decoded = decodeCssEscapes(identifier);
            return CSS_FETCH_IDENTIFIERS.has(decoded.toLowerCase()) ? decoded : identifier;
        });
    }

    // 白名单：只放行能证明不出网的地址，认不出来的一律当远程拦掉。
    // 相对地址用浏览器同款的 URL 解析器判断：解析后仍是本站才算本地，
    // 这样 Tab/换行/控制字符被删掉后变成的 `//host`、查询参数里的冒号都按浏览器的实际结果处理。
    // 用两个协议不同的虚构基准各解析一次，都留在基准站点才算本地：
    // 带协议或 `//host` 的地址（包括恰好写成基准域名的）、`https:foo` 这种随页面协议变化的写法都会被排除。
    const LOCAL_BASES = ['https://local-a.invalid/', 'http://local-b.invalid/'];
    function provablyLocal(value) {
        const url = String(value ?? '').trim();
        if (url === '') return true;
        if (/^(?:cid:|blob:|data:image\/)/i.test(url)) return true;
        // HTML 属性里的反斜杠会被浏览器当成 /，含义随协议变化，一律当远程。
        if (url.includes('\\')) return false;
        try {
            return LOCAL_BASES.every(base => new URL(url, base).origin === new URL(base).origin);
        } catch {
            return false;
        }
    }

    // 按 HTML 标准的 srcset 语法拆候选（只认 ASCII 空白）：地址是一段不含空白的文本（data: 里的逗号属于地址），
    // 描述符到括号外的逗号为止，括号只有「在内 / 不在」两种状态。返回 { url, text }，text 是候选原文。
    // 信任模式且有远程 <base> 时置位：CSS 和 SVG 属性里的相对地址原本按那个 base 解析，删掉 base 后会改指阅读站点，按远程处理。
    let remoteBaseActive = false;
    function cssUrlIsLocal(value) {
        const url = String(value ?? '').trim();
        if (remoteBaseActive && url && !/^(?:#|cid:|blob:|data:image\/)/i.test(url)) return false;
        return provablyLocal(url);
    }

    // URL 解析器只去掉首尾的 C0 控制字符和空格；String#trim 还会去掉不换行空格等，会改变链接落点
    function trimUrl(value) {
        return String(value ?? '').replace(/^[\x00-\x20]+|[\x00-\x20]+$/g, '');
    }

    function srcsetCandidates(value) {
        const source = String(value ?? '');
        const candidates = [];
        let i = 0;
        while (i < source.length) {
            while (i < source.length && /[\t\n\f\r ,]/.test(source[i])) i += 1;
            const start = i;
            while (i < source.length && !/[\t\n\f\r ]/.test(source[i])) i += 1;
            let url = source.slice(start, i);
            if (url.endsWith(',')) {
                url = url.replace(/,+$/, '');
            } else {
                let inParens = false;
                while (i < source.length && !(source[i] === ',' && !inParens)) {
                    if (source[i] === '(') inParens = true;
                    else if (source[i] === ')') inParens = false;
                    i += 1;
                }
            }
            // 只去 ASCII 空白：String#trim 会去掉地址开头的全角空格等，和 url 的长度对不上
            if (url) candidates.push({ url, text: source.slice(start, i).replace(/[\t\n\f\r ]+$/, '').replace(/,+$/, '') });
        }
        return candidates;
    }

    // 单个候选能证明是本地：地址里没有任何空白字符、能证明不出网，描述符只能是 1x、100w 这类合法写法。
    // 描述符不合法时浏览器会丢掉这个候选、继续往后解析，这里一律按「认不出」处理。
    function srcsetCandidateIsLocal(candidate) {
        // 候选按 ASCII 空白拆分，地址里的全角空格、不换行空格等属于地址本身（浏览器同样处理）
        return !/[\t\n\f\r ]/.test(candidate.url) && provablyLocal(candidate.url)
            && srcsetDescriptorsValid(candidate.text.slice(candidate.url.length));
    }

    // 描述符按 HTML 规则校验：宽度 100w（正整数）、密度 1.5x/.5x/5e-1x（非负浮点数）、h 只能跟 w 一起，
    // 每种最多一个，w 和 x 不能同时出现。
    function srcsetDescriptorsValid(text) {
        const trimmed = text.replace(/^[\t\n\f\r ]+|[\t\n\f\r ]+$/g, '');
        const parts = trimmed ? trimmed.split(/[\t\n\f\r ]+/) : [];
        let width = 0;
        let density = 0;
        let height = 0;
        for (const part of parts) {
            if (/^\d+w$/i.test(part) && Number.parseInt(part, 10) > 0) width += 1;
            else if (/^\d+h$/i.test(part) && Number.parseInt(part, 10) > 0) height += 1;
            else if (/^(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?x$/i.test(part)) density += 1;
            else return false;
        }
        return width <= 1 && density <= 1 && height <= 1 && !(width && density) && !(height && !width);
    }

    function srcsetIsLocal(value) {
        return srcsetCandidates(value).every(srcsetCandidateIsLocal);
    }

    // CSS 里的地址先去引号、还原转义（`\68ttps:` 即 https:）再判断；还原后仍有反斜杠就当远程。
    function cssValue(token) {
        return decodeCssEscapes(/^["']/.test(token) ? token.slice(1, -1) : token);
    }

    function blockCssUrls(cssText, onBlocked) {
        // CSS 解析前会把 \r\n、\r、\f 统一成 \n，先照做，否则 `u\72\r\nl(` 这类转义还原不出来。
        const css = normalizeCssFetchIdentifiers(cssText.replace(/\r\n?|\f/g, '\n'));
        if (!CSS_FETCHES.test(css)) return cssText;
        // 单次从左到右扫描：stack 记录括号是否属于资源函数，tail 是当前语句已扫过的部分（注释、字符串、url() 已折叠）。
        const stack = [];
        let tail = '';
        let unsafe = false;
        let blocked = 0;
        // 空白压成一个，样式表顶层会被忽略的 <!-- 和 --> 当空白，免得 @import 判定被它们或超长空白挤掉
        const appendTail = (text) => {
            tail = (tail + text).replace(/<!--|-->/g, ' ').replace(/\s+/g, ' ').slice(-128);
        };
        const advance = (text) => {
            for (const match of text.matchAll(CSS_STRUCTURE)) {
                const token = match[0];
                if (token === ')') stack.pop();
                else if (token === ';' || token === '{' || token === '}') stack.length = 0;
                else if (CSS_INDIRECT_OPEN.test(token)) {
                    // 资源函数里引用变量：地址在别处定义，这里改写不到，整段丢弃。
                    if (stack.includes(true)) unsafe = true;
                    stack.push(false);
                } else if (/^type\($/i.test(token)) {
                    stack.push('type'); // image-set() 候选的 type("image/gif") 参数是 MIME 类型，不是地址
                } else stack.push(CSS_RESOURCE_OPEN.test(token));
            }
            const boundary = Math.max(text.lastIndexOf(';'), text.lastIndexOf('{'), text.lastIndexOf('}'));
            if (boundary >= 0) tail = '';
            appendTail(boundary >= 0 ? text.slice(boundary + 1) : text);
        };
        let output = '';
        let last = 0;
        CSS_TOKEN.lastIndex = 0;
        for (let match; (match = CSS_TOKEN.exec(css));) {
            const [token, urlArg, str] = match;
            advance(css.slice(last, match.index));
            let replacement = token;
            if (urlArg !== undefined) {
                // @namespace url(...) 只是命名空间标识，不会发请求，替换反而让选择器失效。
                const isNamespace = /^\s*@namespace\s+(?:[-\w]+\s+)?$/i.test(tail);
                if (!isNamespace && !cssUrlIsLocal(cssValue(urlArg))) {
                    blocked += 1;
                    replacement = `url(${TRANSPARENT_PIXEL})`;
                }
                appendTail('url()');
            } else if (str !== undefined) {
                const isResource = (stack.includes(true) && stack[stack.length - 1] !== 'type') || /^\s*@import\s*$/i.test(tail);
                if (isResource && !cssUrlIsLocal(cssValue(str))) {
                    blocked += 1;
                    replacement = `"${TRANSPARENT_PIXEL}"`;
                }
                appendTail('""');
            } else {
                appendTail(token.startsWith('/*') ? ' ' : 'x'); // 注释算空白，转义字符算标识符的一部分
            }
            output += css.slice(last, match.index) + replacement;
            last = match.index + token.length;
        }
        advance(css.slice(last));
        output += css.slice(last);
        // 认不出的写法（未闭合的 url(、未闭合的字符串、资源函数里引用变量）浏览器仍可能照常请求，整段丢弃。
        if (unsafe || /url\(|["']/i.test(css.replace(CSS_TOKEN, ''))) {
            onBlocked();
            return '';
        }
        for (let i = 0; i < blocked; i += 1) onBlocked();
        return output;
    }

    // 资源写法：url()、image-set()/image()/cross-fade()/src()，以及 CSS 转义（转义能把函数名藏起来）。
    const CSS_RESOURCE_HINT = /url\s*\(|image-set|image\s*\(|cross-fade|\bsrc\s*\(|\\/i;
    // 声明块里有 all 时，排在它前面的属性（包括自定义属性）读到的都是 all 的值，逐条检查不可靠。
    const CSS_ALL_DECLARATION = /(?:^|[;{\s])all\s*:/i;

    // 值里用到这些函数时，浏览器只保留原文、用到时才代入（var/env/attr/if、@function 定义的 --名字()）。
    const CSS_SUBSTITUTION = /\b(?:var|env|attr|if)\(|--[^\s(){}[\];:,'"]*\(/i;

    // 代入类的值（浏览器只保留原文）：没有反斜杠、扫描后既没有远程资源、也没有资源函数里引用变量，才算安全。
    function substitutionValueIsSafe(raw) {
        // 「\3c 」是本文件给 <style> 回写时自己加的 < 转义（信任模式会再改写一遍），只代表 <，拼不出函数名
        const value = raw.replace(/\\3c /gi, '<');
        if (!CSS_RESOURCE_HINT.test(value)) return true;
        if (value.includes('\\')) return false;
        let blocked = 0;
        return blockCssUrls(value, () => { blocked += 1; }) === value && blocked === 0;
    }

    // 一条声明的值（浏览器解析后序列化的文本）。返回新值；返回 null 表示整条删掉。
    function rewriteCssValue(property, value, onBlocked) {
        // 自定义属性、含代入函数的值看不到最终结果；含反斜杠的值可能藏着转义过的函数名：不能证明安全就整条删掉。
        if (property.startsWith('--') || value.includes('\\') || CSS_SUBSTITUTION.test(normalizeCssFetchIdentifiers(value))) {
            if (substitutionValueIsSafe(value)) return value;
            onBlocked();
            return null;
        }
        const cleaned = blockCssUrls(value, onBlocked);
        return cleaned === '' && value !== '' ? null : cleaned;
    }

    // 简写里用了 var() 之类时，各长属性取到的都是空串，值只留在简写上：按名字往上找到那个简写。
    function pendingShorthand(declarations, longhand) {
        for (let name = longhand; name.indexOf('-', 1) > 0;) {
            name = name.slice(0, name.lastIndexOf('-'));
            const value = declarations.getPropertyValue(name);
            if (value) return { name, value };
        }
        return null;
    }

    // failClosedPending：原文里有资源写法时，取不到值的长属性（简写含代入函数又被部分覆盖）一律删掉。
    function rewriteDeclarations(declarations, onBlocked, failClosedPending = true) {
        let changed = false;
        let countedPending = false;
        for (const property of Array.from(declarations)) {
            // 认不出的声明（例如 @function 里的 result）交给上层按整条规则处理
            if (typeof property !== 'string') throw new TypeError('unsupported declaration');
            const value = declarations.getPropertyValue(property);
            if (value === '') {
                const shorthand = pendingShorthand(declarations, property);
                if (shorthand) {
                    if (!substitutionValueIsSafe(shorthand.value)) {
                        declarations.removeProperty(shorthand.name);
                        onBlocked();
                        changed = true;
                    }
                    continue;
                }
                if (!failClosedPending) continue;
                declarations.removeProperty(property);
                changed = true;
                if (!countedPending) onBlocked();
                countedPending = true;
                continue;
            }
            const next = rewriteCssValue(property, value, onBlocked);
            if (next === value) continue;
            changed = true;
            if (next !== null) declarations.setProperty(property, next, declarations.getPropertyPriority(property));
            // 新值被浏览器静默拒绝时原值还在，直接删掉
            if (next === null || declarations.getPropertyValue(property) === value) declarations.removeProperty(property);
        }
        return changed;
    }

    // 删一条规则：@keyframes 里的关键帧按 keyText 删（传下标会静默失败）。同名关键帧有多条时按名字删会删错
    // （删的是最后一条），直接抛给外层整组删掉。删完核对目标规则确实不在了，否则也抛给外层。
    function deleteCssRule(owner, index, rule) {
        const before = owner.cssRules.length;
        if (typeof owner.appendRule === 'function') {
            if (Array.from(owner.cssRules).filter(item => item.keyText === rule.keyText).length > 1) {
                throw new Error('ambiguous keyframe rule');
            }
            owner.deleteRule(rule.keyText);
        } else {
            owner.deleteRule(index);
        }
        if (owner.cssRules.length !== before - 1 || Array.from(owner.cssRules).includes(rule)) {
            throw new Error('deleteRule failed');
        }
    }

    // 声明块里是否有 all：all 会展开成几百个长属性，序列化时不一定写出 all 本身，几种信号都看。
    function hasAllDeclaration(declarations, text) {
        return Array.from(declarations).includes('all') || CSS_ALL_DECLARATION.test(text)
            || declarations.getPropertyValue('all') !== '' || declarations.length > 150;
    }

    // sheetHasHints：整段样式表原文里有资源写法。
    function rewriteCssRules(rules, owner, onBlocked, sheetHasHints = true) {
        for (let i = rules.length - 1; i >= 0; i -= 1) {
            const rule = rules[i];
            try {
                // 含 all 的规则逐条读值不可靠（排在 all 前面的属性读到的是 all 的值），只看这条规则的文本（rule.cssText 会完整写出自定义属性的值）：
                // 能证明没有远程资源就原样保留，否则整条删掉
                const containsAll = rule.style && hasAllDeclaration(rule.style, rule.cssText);
                if (containsAll && !substitutionValueIsSafe(rule.cssText)) {
                    deleteCssRule(owner, i, rule);
                    onBlocked();
                    continue;
                }
                // @function 的返回值可以是不带 url( 的地址字符串，调用处也看不出来，整条删掉
                if (/^@function\b/i.test(rule.cssText)) throw new Error('css function rule');
                if (rule.style && !containsAll) rewriteDeclarations(rule.style, onBlocked, sheetHasHints);
                if (rule.cssRules) rewriteCssRules(rule.cssRules, rule, onBlocked, sheetHasHints);
                // 不认识的规则（@property、@counter-style 等）带资源写法就整条删掉；@namespace url() 只是标识，不发请求。
                if (!rule.style && !rule.cssRules && !/^@namespace\b/i.test(rule.cssText) && CSS_RESOURCE_HINT.test(rule.cssText)) {
                    deleteCssRule(owner, i, rule);
                    onBlocked();
                }
            } catch (error) {
                // 处理不了的规则（@function 等新语法，返回值可能是不带 url( 的地址字符串）一律删掉；
                // 删不掉就再往上抛，由外层删掉更大的规则或整段样式
                deleteCssRule(owner, i, rule);
                onBlocked();
            }
        }
    }

    // 解析用的文档要和正文 iframe 一样是标准模式（DOMPurify/DOMParser 的文档可能是怪异模式，会多认出 width:100 这类写法）。
    let standardsDocument = null;
    function createStyleProbe() {
        standardsDocument = standardsDocument || root.document.implementation.createHTMLDocument('');
        return standardsDocument.createElement('div');
    }

    // style 属性交给浏览器解析：浏览器怎么理解，就按什么改写；改了才回写序列化后的文本。
    function rewriteInlineStyle(el, onBlocked) {
        try {
            const probe = createStyleProbe();
            const original = el.getAttribute('style');
            const hasHints = CSS_RESOURCE_HINT.test(original);
            probe.setAttribute('style', original);
            // 识别 all 时原文去掉注释、还原转义再查，防 /**/all: 和 \61ll: 这类写法；多认出来只会走下面更严的分支
            const flat = decodeCssEscapes(original.replace(/\/\*[\s\S]*?\*\//g, ''));
            if (hasAllDeclaration(probe.style, flat)) {
                // 含 all：逐条读值不可靠（排在 all 前面的属性读到的是 all 的值），只看整段原文：
                // 能证明没有远程资源就原样保留，否则整段样式去掉。证明用原文（扫描器自己分辨注释和字符串，有反斜杠就不算安全），
                // 不用上面的 flat：字符串里的 /* 会被当成注释开头，把中间的声明一起删掉
                if (!substitutionValueIsSafe(original)) {
                    el.removeAttribute('style');
                    onBlocked();
                }
                return;
            }
            // 原文有资源写法时一律用解析结果回写：被浏览器丢掉的声明（可能带远程地址）不会原样留下
            if (rewriteDeclarations(probe.style, onBlocked, hasHints) || hasHints) {
                if (probe.style.cssText) el.setAttribute('style', probe.style.cssText);
                else el.removeAttribute('style');
            }
        } catch {
            el.removeAttribute('style');
            onBlocked();
        }
    }

    // <style> 交给浏览器的样式表解析器，逐条改写后用解析结果回写；replaceSync 不接受 @import，导入规则因此直接丢掉。
    function rewriteStyleElement(el, onBlocked) {
        const text = el.textContent || '';
        if (!text.trim()) return;
        try {
            const sheet = new root.CSSStyleSheet();
            sheet.replaceSync(text);
            // replaceSync 会丢掉全部 @import；只数注释和字符串以外的，用于提示条计数
            const shape = normalizeCssFetchIdentifiers(text.replace(/\r\n?|\f/g, '\n')).replace(CSS_TOKEN, ' ');
            (shape.match(/@import/gi) || []).forEach(() => onBlocked());
            rewriteCssRules(sheet.cssRules, sheet, onBlocked, CSS_RESOURCE_HINT.test(text));
            // 序列化会把 \3c/style\3e 这类转义还原成真的 </style>，写回 <style> 会提前结束标签、把后面的文本当 HTML。
            // 信任模式下再解析时 <style> 还可能落进 MathML、内容按标记解析，所以跟在字母、/、!、? 前的 < 都转义；
            // CSS 里这类 < 只会出现在字符串中，转义成 \3c 后含义不变（范围查询 width < 400px 后面是空格，不受影响）。
            el.textContent = Array.from(sheet.cssRules, rule => rule.cssText).join('\n').replace(/<(?=[a-z\/!?])/gi, '\\3c ');
        } catch {
            el.textContent = '';
            onBlocked();
        }
    }

    function rewriteElement(el, onBlocked) {
        const tag = el.localName;
        // 信任模式不净化，但脚本和事件属性同样能发请求，开关开启时一并去掉。
        // 它们不一定是远程资源，不计入拦截数；净化模式下 DOMPurify 已经去掉。
        if (tag === 'script') {
            el.remove();
            return;
        }
        // <noscript> 的内容在脚本关闭时按元素解析，脚本开启时按纯文本解析，
        // 两边会解析出不同的东西。脚本已经去掉，直接展开成子节点，两种解析结果一致；子节点仍在本轮遍历里改写。
        if (tag === 'noscript') {
            el.replaceWith(...el.childNodes);
            return;
        }
        // getAttributeNames：<form> 里 name="attributes" 的控件会遮住 el.attributes
        for (const name of el.getAttributeNames()) {
            if (/^on/i.test(name)) el.removeAttribute(name);
        }
        // 以下几类只会出现在信任模式（DOMPurify 会先去掉）：自动跳转、内嵌文档、SVG 动画改 href。
        if (tag === 'meta' && /^\s*refresh\s*$/i.test(el.getAttribute('http-equiv') || '')) {
            el.remove();
            onBlocked();
            return;
        }
        if ((tag === 'set' || tag === 'animate') && /^(?:xlink:)?href$|^src$/i.test(el.getAttribute('attributeName') || '')) {
            el.remove();
            onBlocked();
            return;
        }
        if (el.hasAttribute('srcdoc')) {
            el.removeAttribute('srcdoc');
            onBlocked();
        }
        let blockedImageUrl = '';
        // Attribution Reporting：attributionsrc 的值是空格分隔的地址列表，加载时会后台请求，有非本地地址就去掉
        const attribution = el.getAttribute('attributionsrc');
        if (attribution && !attribution.trim().split(/\s+/).every(cssUrlIsLocal)) {
            el.removeAttribute('attributionsrc');
            onBlocked();
        }
        for (const name of URL_ATTRIBUTES) {
            const value = el.getAttribute(name);
            if (value === null || ((name === 'href' || name === 'xlink:href') && (tag === 'a' || tag === 'area'))) continue;
            if (name.endsWith('srcset')) {
                if (srcsetIsLocal(value)) continue;
                // 只去掉远程候选，本地候选（含描述符）保留；保留下来的部分复核不过就整条去掉。
                const candidates = srcsetCandidates(value);
                const remote = candidates.filter(candidate => !srcsetCandidateIsLocal(candidate));
                const kept = candidates.filter(srcsetCandidateIsLocal).map(candidate => candidate.text).join(', ');
                if (kept && srcsetIsLocal(kept)) el.setAttribute(name, kept);
                else el.removeAttribute(name);
                for (let n = 0; n < Math.max(remote.length, 1); n += 1) onBlocked();
                if (!blockedImageUrl) blockedImageUrl = remote.length ? remote[0].url : value.trim();
                // <source> 上被拦的地址记到 <picture>，后面的 <img> 显示提示时用
                if (tag === 'source' && el.parentElement?.localName === 'picture' && !el.parentElement.blockedImageUrl) {
                    el.parentElement.blockedImageUrl = blockedImageUrl;
                }
                continue;
            }
            if (provablyLocal(value) && !(DOCUMENT_EMBEDS.has(tag) && /^\s*data:/i.test(value))) continue;
            // 直接去掉属性，不留原地址：<img> 没有 src 时浏览器不发请求，有 alt 会显示 alt 文字。
            el.removeAttribute(name);
            onBlocked();
            if (!blockedImageUrl) blockedImageUrl = value.trim();
        }
        // 不在链接里、又没有 alt、也没有剩下本地图的 <img> 被拦后什么都看不到，在旁边留一行纯文本原地址（不可点、不预取）。
        // 是否还有本地图只看 <img> 自己：<source> 是否生效取决于正文 iframe 的宽度等条件，这里判断不了。
        if (tag === 'img' && !blockedImageUrl && el.parentElement?.localName === 'picture') {
            blockedImageUrl = el.parentElement.blockedImageUrl || '';
        }
        const hasLocalImage = (el.getAttribute('src') || '').trim() || (el.getAttribute('srcset') || '').trim();
        if (tag === 'img' && blockedImageUrl && !hasLocalImage
            && !el.closest('a[href], a[*|href], area[href]') && !(el.getAttribute('alt') || '').trim()) {
            const note = el.ownerDocument.createElement('span');
            note.setAttribute('style', 'display:inline-block;color:#888;font-size:12px;word-break:break-all;');
            note.textContent = `[已拦截远程图片] ${blockedImageUrl}`;
            el.after(note);
        }
        // SVG 等非 HTML 元素的属性（fill、mask、clip-path 等）按 CSS 解析：能证明本地的 url() 放行，其余资源写法整条属性删掉。
        if (el.namespaceURI !== HTML_NS) {
            for (const attr of [...el.attributes]) {
                // style 在下面单独处理；href/xlink:href 是地址不是 CSS，上面已经处理过。
                if (attr.name === 'style' || attr.name === 'href' || attr.name === 'xlink:href') continue;
                const rest = attr.value.replace(/url\(\s*(["']?)([^"'()\\\s]*)\1\s*\)/gi, (match, quote, url) => (cssUrlIsLocal(url) ? '' : match));
                if (CSS_RESOURCE_HINT.test(rest)) {
                    el.removeAttribute(attr.name);
                    onBlocked();
                }
            }
        }
        if (el.hasAttribute('style')) rewriteInlineStyle(el, onBlocked);
        if (tag === 'style') rewriteStyleElement(el, onBlocked);
    }

    // 所有元素，包括 <template> 内容里的（querySelectorAll 不进 template.content）
    function* allElements(node, selector = '*') {
        for (const el of node.querySelectorAll(selector)) {
            yield el;
            if (el.localName === 'template' && el.content) yield* allElements(el.content, selector);
        }
    }

    function rewriteTree(node, onBlocked) {
        for (const el of node.querySelectorAll('*')) {
            rewriteElement(el, onBlocked);
            // <template> 的内容不在 querySelectorAll 范围内，再解析时可能变成 shadow root。
            if (el.localName === 'template' && el.content) rewriteTree(el.content, onBlocked);
        }
    }

    // 在净化后统一指定网页链接的目标，避免邮件自带的 target 或 <base> 覆盖阅读器策略。
    function prepareEmailLinks(node) {
        for (const link of allElements(node, 'a, area, base[target], template')) {
            if (link.localName === 'template') continue;
            link.removeAttribute('target');
            if (link.localName === 'base') continue;
            const href = trimUrl(link.getAttribute('href') ?? link.getAttribute('xlink:href'));
            if (!href || href.startsWith('#')) continue;
            // 只判断协议，不改写落点。相对链接及 //host 按网页地址处理。
            try {
                const { protocol } = new URL(href, LOCAL_BASES[0]);
                if (protocol !== 'http:' && protocol !== 'https:') continue;
            } catch {
                continue;
            }
            link.setAttribute('target', '_blank');
            link.setAttribute('rel', 'noopener noreferrer');
        }
    }

    /**
     * 处理邮件链接并按需拦截远程资源，返回 { html, blocked }。
     * purifyConfig 为对象时先用 DOMPurify 净化（RETURN_DOM，不多一次序列化）；
     * 为 null 时（信任模式）不净化，用 DOMParser 解析后改写链接和资源地址再序列化。
     * 拦截远程资源时，信任模式序列化后再解析可能冒出原本是惰性文本的元素（MathML、noembed 等解析差异，mXSS 类），
     * 所以按 iframe 的解析方式把输出再改写一遍，直到输出不再变化，保证 iframe 解析出的就是检查过的内容；
     * 3 遍不收敛或改写出错就退回默认净化。
     */
    function prepareEmailContent(html, purifyConfig, blockRemote = false) {
        if (purifyConfig || !blockRemote) return rewriteOnce(html, purifyConfig, blockRemote);
        try {
            let result = rewriteOnce(html, null);
            for (let pass = 0; pass < 3; pass += 1) {
                const again = rewriteOnce(result.html, null);
                if (again.html === result.html && again.blocked === 0) return result;
                result = { html: again.html, blocked: result.blocked + again.blocked };
            }
        } catch {
            // 改写出错（例如 <form> 控件遮住了 getAttribute 等 DOM 方法）同样退回净化
        }
        const fallback = rewriteOnce(html, {});
        return { html: fallback.html, blocked: fallback.blocked + 1 };
    }

    function rewriteOnce(html, purifyConfig, blockRemote = true) {
        let blocked = 0;
        const onBlocked = () => { blocked += 1; };
        if (purifyConfig) {
            // 只改写 body 内部：输出是 body.innerHTML，<body> 自身的属性不会输出，也不计数。
            const body = root.DOMPurify.sanitize(String(html || ''), { ...purifyConfig, RETURN_DOM: true });
            if (blockRemote) rewriteTree(body, onBlocked);
            prepareEmailLinks(body);
            return { html: body.innerHTML, blocked };
        }
        // 阅读器把正文放进 <!DOCTYPE html> 文档的 <body> 里，这里按同样的上下文解析
        const doc = new DOMParser().parseFromString(`<!DOCTYPE html><body>${String(html || '')}`, 'text/html');
        prepareEmailLinks(doc);
        if (!blockRemote) return { html: doc.documentElement.outerHTML, blocked };
        // 远程 base 标志从这里起到改写结束都有效；中途出错（包括补全地址时）也要复位，否则会带到下一封邮件
        try {
            const base = Array.from(doc.getElementsByTagName('base')).find(item => item.namespaceURI === HTML_NS && item.hasAttribute('href'));
            remoteBaseActive = Boolean(base && !provablyLocal(base.getAttribute('href')));
            if (remoteBaseActive) {
                // 远程 <base> 会被删掉：凡是按原 base 和去掉 base 后解析结果不同的地址，都先写成原来的绝对地址。
                // 链接因此落点不变；图片等资源变成远程绝对地址，接下来照常被拦，提示里显示的也是原地址。
                let baseUrl = null;
                try {
                    baseUrl = new URL(trimUrl(base.getAttribute('href')), root.location?.href);
                } catch {
                    // base 不是合法地址时浏览器也不会用它
                }
                const resolveAgainstBase = (raw) => {
                    const withBase = new URL(raw, baseUrl).href;
                    return withBase === new URL(raw, root.location?.href).href ? raw : withBase;
                };
                for (const el of baseUrl ? allElements(doc) : []) {
                    // 表单提交地址只补全，不拦截
                    for (const name of [...URL_ATTRIBUTES, 'action', 'formaction']) {
                        const raw = el.getAttribute(name);
                        if (raw === null || el === base) continue;
                        try {
                            if (name.endsWith('srcset')) {
                                // 逐个候选补全：某个候选解析不了时保持原样（后面按原规则判断），不影响其他候选
                                el.setAttribute(name, srcsetCandidates(raw).map((candidate) => {
                                    try {
                                        return resolveAgainstBase(candidate.url) + candidate.text.slice(candidate.url.length);
                                    } catch {
                                        return candidate.text;
                                    }
                                }).join(', '));
                            } else {
                                const next = resolveAgainstBase(trimUrl(raw));
                                if (next !== trimUrl(raw)) el.setAttribute(name, next);
                            }
                        } catch {
                            // 解析不了的地址保持原样，后面按原规则判断
                        }
                    }
                }
            }
            const documentElement = doc.documentElement;
            rewriteElement(documentElement, onBlocked);
            rewriteTree(documentElement, onBlocked);
            return { html: documentElement.outerHTML, blocked };
        } finally {
            remoteBaseActive = false;
        }
    }

    root.RemoteContentPolicy = {
        BLOCKING_CSP_META,
        prepareEmailContent,
        blockRemoteContent: (html, purifyConfig) => prepareEmailContent(html, purifyConfig, true),
        provablyLocal,
        srcsetIsLocal,
        blockCssUrls,
    };
})(typeof window !== 'undefined' ? window : globalThis);
