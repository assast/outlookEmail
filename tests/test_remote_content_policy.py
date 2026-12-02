import base64
import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / 'static' / 'js' / 'remote-content-policy.js'


def run_policy(scenario):
    script = r'''
const fs = require('fs');
const vm = require('vm');
const sandbox = {URL};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(POLICY, 'utf8'), sandbox);
console.log(JSON.stringify(vm.runInContext(SCENARIO, sandbox)));
'''.replace('POLICY', json.dumps(str(POLICY))).replace('SCENARIO', json.dumps(scenario))
    result = subprocess.run(['node', '-e', script], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_only_provably_local_urls_are_kept():
    local = ['', 'cid:logo@x', 'CID:logo', 'data:image/png;base64,AAAA', 'blob:https://h/1',
             '/static/a.png', './a.png', '../a.png', 'a.png', '?x=1', '#top', 'images/logo.png?time=09:30']
    remote = ['http://t.example/p.gif', 'HTTPS://t.example/p.gif', '//t.example/p.gif',
              '\\\\t.example/p.gif', '/\\t.example/p.gif', ' https://t.example/p.gif',
              'ht\ttps://t.example/p.gif', 'data:text/html,x', 'javascript:alert(1)', 'ftp://t.example/a',
              '/\t/t.example/p.gif', '/\n/t.example/p.gif', '\x01//t.example/p.gif',
              'https://local-a.invalid/x.png', '//local-b.invalid/x.png', 'https:t.example/x.png']
    result = run_policy('({local: %s.map(u => RemoteContentPolicy.provablyLocal(u)),'
                        ' remote: %s.map(u => RemoteContentPolicy.provablyLocal(u))})'
                        % (json.dumps(local), json.dumps(remote)))
    assert result['local'] == [True] * len(local)
    assert result['remote'] == [False] * len(remote)


def test_srcset_needs_every_candidate_local():
    result = run_policy('''[
        RemoteContentPolicy.srcsetIsLocal('a.png 1x, /b.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('a.png 1x, https://t.example/b.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('//t.example/a.png 1x'),
        RemoteContentPolicy.srcsetIsLocal('data:image/png;base64,//8AAA== 1x, b.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('a.png ), https://t.example/7.png'),
        RemoteContentPolicy.srcsetIsLocal('a.png (( ) , https://t.example/8.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('local.png\u000b(1, https://t.example/v.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('local.png\u00a0(1, https://t.example/nbsp.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('a.png data:image/x,https://t.example/swallow.gif 2x'),
        RemoteContentPolicy.srcsetIsLocal('a.png (data:image/x),https://t.example/swallow2.gif 2x'),
        RemoteContentPolicy.srcsetIsLocal('/preview.png?variant=small,https://example.invalid/logo 1x'),
        RemoteContentPolicy.srcsetIsLocal('logo.png .5x, logo2.png 5e-1x, logo3.png 100w 50h'),
        RemoteContentPolicy.srcsetIsLocal('logo.png 2.5w'),
        RemoteContentPolicy.srcsetIsLocal('logo.png 1x 2x'),
        RemoteContentPolicy.srcsetIsLocal('\u3000商品\u3000图片.png 2x'),
        RemoteContentPolicy.srcsetIsLocal('logo.png \u00a0'),
    ]''')
    assert result == [True, False, False, True, False, False, False, False, False, False, True, True, False, False, True, False]


def run_css(cases):
    return run_policy('''%s.map(css => {
        let blocked = 0;
        const cleaned = RemoteContentPolicy.blockCssUrls(css, () => { blocked += 1; });
        return {cleaned, blocked};
    })''' % json.dumps(list(cases)))


def test_css_remote_urls_are_replaced_and_counted():
    cases = {
        'background:url(https://t.example/bg.png)': 1,
        "background-image:url( 'http://t.example/bg.png' )": 1,
        'background:url(//t.example/bg.png)': 1,
        'background:u\\72l(https://t.example/bg.png)': 1,
        'background-image:image-set("https://t.example/a.png" 1x, url(https://t.example/b.png) 2x)': 2,
        '@import "https://t.example/a.css"; @import url(https://t.example/b.css);': 2,
        'background:url(cid:inline-logo)': 0,
        'background:url(data:image/png;base64,AAAA)': 0,
        'color:red;font-family:"Segoe UI"': 0,
        'background:URL(https://t.example/upper.gif)': 1,
        'background:u\\52l(https://t.example/upper-escaped.gif)': 1,
        'background:url("https://t.example/p.gif?x=\'")': 1,
        'background:url("https://t.example/a\\"b.png")': 1,
        '@import "https://t.example/a.css?x=\'";': 1,
        '@IMPORT/**/"https://t.example/comment.css";': 1,
        "background:url('/\t/t.example/tab.gif')": 1,
        '/* don\'t */ .a{background:url(https://t.example/c.gif)} /* it\'s */': 1,
        '.q:before{content:"Tip: "} .h{background:url(/static/a.png)}': 0,
        'a[href^="mailto:"]{color:blue} .logo{background:url(cid:logo)} li::before{content:"\\2022"}': 0,
        '@namespace url(http://www.w3.org/1999/xhtml); .a{background:url(cid:x)}': 0,
        'background-image:image-set("a.png" 1x, "/b.png" 2x)': 0,
        'font-family:"/*";background-image:image-set(/**/"https://t.example/b.png" 1x)': 1,
        '@import "/*";@import/**/"https://t.example/c.css";': 1,
        '--a: "@namespace /*"; background: /**/ url(https://t.example/ns.png)': 1,
        "--a: '/*'; background-image: image-set('*/' type('image/x'), 'https://t.example/is.png' 1x)": 1,
        'background: u\\72\r\nl(https://t.example/crlf.png)': 1,
        'background-image:image-set(cross-fade(url(cid:a), url(cid:b), 50%) 1x, "https://t.example/n1.png" 2x)': 1,
        'background-image:image-set(image("a.png") 1x, "https://t.example/n2.png" 2x)': 1,
        'background:url(\\68ttps://t.example/escaped.png)': 1,
        'color:blue;background:url(My\\ Logo.png)': 0,
        "--a:\\'; background:url(https://t.example/escaped-quote.png); /* ' */": 1,
        '--a:\\/*; background:url(https://t.example/escaped-comment.png); --b:*/': 1,
        # type() 的参数是 MIME 类型，不是地址
        'background-image:image-set("a.png" type("image/png"), "https://t.example/t2.png" 2x)': 1,
        'background-image:image-set("a.png" type("https://t.example/mime"))': 0,
    }
    result = run_css(cases)
    for (css, expected), item in zip(cases.items(), result):
        # 需求：有远程资源时去掉并提示（计数大于 0）；没有时原样保留、不提示
        if expected:
            assert 't.example' not in item['cleaned'], css
            assert item['blocked'] > 0, css
        else:
            assert item['cleaned'] == css
            assert item['blocked'] == 0, css


def test_unparseable_css_with_fetches_is_dropped():
    cases = [
        'background:url(https://t.example/unterminated.gif',
        '@import "https://t.example/eof.css',
        'a{content:"x\n} b{background:url(https://t.example/n.gif)} c{color:red}',
        '--x:"https://t.example/var.png";background-image:image-set(var(--x) 1x)',
        ':root{--x:"https://t.example/var.png"} p{background-image:image-set(v\\61r(--x) 1x)}',
        'background-image:image-set(--u() 1x)',
        "background-image:image-set(if(style(--a: 1): 'a.png'; else: 'b.png') 1x)",
        'background-image:image-set(--图() 1x)',
        "background-image:image-set(i\\66(style(--a: 1): 'a.png'; else: 'b.png') 1x)",
    ]
    for css, item in zip(cases, run_css(cases)):
        assert 't.example' not in item['cleaned'], css
        assert item['blocked'] > 0, css


def test_css_placeholder_pixel_is_transparent():
    b64 = re.search(r"TRANSPARENT_PIXEL = 'data:image/gif;base64,([^']+)'", POLICY.read_text(encoding='utf-8')).group(1)
    gif = base64.b64decode(b64)
    gce = gif.index(b'\x21\xf9\x04')
    assert gif[gce + 3] & 1, 'GIF 未开启透明色'
    transparent_index = gif[gce + 6]
    image = gif.index(b'\x2c', gce)
    assert gif[image + 10] == 2  # LZW 最小码长 2：码宽 3 位，先清除码，再是唯一像素的颜色索引
    pixel_index = (gif[image + 12] >> 3) & 0b111
    assert pixel_index == transparent_index


def test_extension_copy_matches_web_policy():
    extension_copy = ROOT / 'browser-extension' / 'remote-content-policy.js'
    assert extension_copy.read_bytes() == POLICY.read_bytes()
    assert (ROOT / 'browser-extension' / 'vendor' / 'dompurify' / 'purify.min.js').read_bytes() == \
        (ROOT / 'static' / 'vendor' / 'dompurify' / 'purify.min.js').read_bytes()
