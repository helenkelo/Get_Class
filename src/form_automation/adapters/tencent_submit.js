const [phase, selector, expectedUrl, previous] = arguments;
const visible = e => e.getClientRects().length && e.offsetWidth && e.offsetHeight &&
    getComputedStyle(e).visibility === 'visible' && getComputedStyle(e).opacity !== '0';
const compact = e => (e.innerText || '').replace(/\s/g, '');
const enabled = e => !e.matches(':disabled') && !e.closest('[inert],[aria-disabled=true],[aria-hidden=true]');
const dialogs = 'dialog,[role=dialog],[role=alertdialog],[aria-modal=true],.dui-dialog,[class*="modal-content" i],[class*="dialog-content" i],.dui-modal';
const actions = 'button,[role=button],a,.dui-button';
const positive = /^(确认|确定|确认提交|确定提交|提交|继续提交)$/;
const prompt = /^(?:请)?(?:再次)?(?:确认|确定|是否)(?:要|继续)?提交(?:你的|您的|本次|该|此)?(?:结果|答卷|表单|收集表|填写内容|报名信息|信息|内容)?(?:吗|么)?[？?！!。]?$/;
const stop = reason => ({status:'blocked', reason});
if (location.href !== expectedUrl || location.hostname !== 'docs.qq.com')
    return stop('腾讯填写页面已变化');
const login = document.querySelector('#header-login-btn');
if ((login && visible(login)) ||
    /请完成安全验证|操作过于频繁|访问受限|登录后才能填写|请完成验证码/.test(document.body.innerText))
    return stop('腾讯页面出现登录或安全提示');

const roots = [...document.querySelectorAll(dialogs)].filter(visible);
if (phase !== 'confirm') {
    if (roots.length || document.querySelector(':modal')) return stop('提交前存在弹窗');
    const hits = [...document.querySelectorAll(selector)].filter(e => visible(e) &&
        compact(e) === '提交' && !e.closest('.question'));
    if (hits.length !== 1 || !enabled(hits[0])) return stop('腾讯提交按钮不可用或不唯一');
    const button = hits[0];
    button.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    function buttonPoint(verticalFraction) {
        const rect = button.getBoundingClientRect();
        return document.elementFromPoint(rect.left + rect.width/2, rect.top + rect.height*verticalFraction);
    }
    function historyPanelAbove(element) {
        for (let node = element; node && node !== document.body; node = node.parentElement) {
            if (node.contains(button) || node.matches('.question,.form-with-history-record') ||
                node.querySelector('input,textarea,select')) break;
            if ([...node.querySelectorAll('button,a,[role=button],div,span')].some(
                label => label.childElementCount === 0 && visible(label) && compact(label) === '清空历史记录'
            )) return true;
        }
        return false;
    }
    let top = buttonPoint(.5);
    if (top && !button.contains(top) && historyPanelAbove(top)) {
        // A different scroll alignment can move the button away from the history panel.
        button.scrollIntoView({block:'end',inline:'nearest',behavior:'instant'});
        top = buttonPoint(.5);
    }
    const covered = !button.contains(top);
    const knownHistoryWithExposedButton = covered && top && historyPanelAbove(top) &&
        [.15, .85].some(fraction => button.contains(buttonPoint(fraction)));
    const knownStickyRegion = top && top.closest('header,footer,[role=banner],[class*="sticky" i]') &&
        !top.closest('button,a,[role=button],[class*="mask" i],[class*="overlay" i]');
    if (!top || (covered && !knownHistoryWithExposedButton && !knownStickyRegion))
        return stop('腾讯提交按钮中心被未知元素遮挡');
    if (phase === 'prepare') return {status:'ready', covered};
    if (phase !== 'submit' || !button.isConnected || !enabled(button)) return stop('腾讯提交按钮状态已变化');
    button.click();
    return {status:'clicked', covered};
}

// Some Tencent prompts have no dialog role. Require a local cancellation action.
// Tencent may put the prompt text in an inner content node and the buttons in a sibling footer.
const nativeDialogs = roots.filter(r => r.matches('.dui-modal.form-confirm'));
if (nativeDialogs.length > 1 || nativeDialogs.some(dialog =>
    roots.some(r => !dialog.contains(r) && !r.contains(dialog))))
    return stop('腾讯页面存在多个弹窗');
const actionable = roots.filter(r => [...r.querySelectorAll(actions)].some(visible));
const candidatesWithControls = actionable.length ? actionable : roots;
const inner = candidatesWithControls.filter(r =>
    !candidatesWithControls.some(other => other !== r && r.contains(other)));
if (!nativeDialogs.length && inner.length > 1) return stop('腾讯页面存在多个弹窗');
let root = nativeDialogs[0] || inner[0];
if (!root) {
    const candidates = new Set();
    for (const e of document.querySelectorAll(actions)) {
        if (!visible(e) || !positive.test(compact(e))) continue;
        for (let n=e.parentElement; n && n!==document.body; n=n.parentElement) {
            if (n.querySelector('.question') || compact(n).length > 220) break;
            if (compact(n).includes('取消') && promptText(n).trim()) { candidates.add(n); break; }
        }
    }
    if (candidates.size > 1) return stop('腾讯提交确认区域不唯一');
    root = [...candidates][0];
}
if (!root) return {status:'waiting'};
const visibleControls = [...root.querySelectorAll(actions)].filter(visible);
const controls = visibleControls.filter(e => !visibleControls.some(parent => parent !== e && parent.contains(e)));
const hits = controls.filter(e => positive.test(compact(e)));
// Read only the prompt. A footer containing “取消 / 确认” is not a prompt.
function promptText(node) {
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (node.nodeType !== Node.ELEMENT_NODE || node.matches(actions) ||
        getComputedStyle(node).display === 'none' || getComputedStyle(node).visibility === 'hidden') return '';
    return [...node.childNodes].map(promptText).join('');
}
const messageArea = nativeDialogs.length ? root.querySelector('.dui-modal-content') : root;
if (!messageArea || !visible(messageArea)) return {status:'waiting'};
const message = promptText(messageArea).replace(/\s/g, '');
if (!message && !controls.length) return {status:'waiting'};
if (!prompt.test(message) || root.querySelector('input,textarea,select,.question'))
    return stop('腾讯弹窗正文不是已识别的提交确认');
if (!hits.length) return {status:'waiting'};
const cancel = controls.filter(e => compact(e) === '取消');
if (hits.length !== 1 || (nativeDialogs.length && cancel.length !== 1) ||
    controls.some(e => e !== hits[0] && !/^(取消|关闭|×|)$/.test(compact(e))))
    return stop('腾讯提交确认弹窗的按钮无法唯一核实');
const key = message.replace(/[？?！!。]$/, '');
if (previous.includes(key)) return {status:'pending'};
if (previous.length >= 2) return stop('腾讯提交确认超过两层');
const button = hits[0];
if (!enabled(button)) return {status:'waiting'};
const rect = button.getBoundingClientRect();
if (!button.contains(document.elementFromPoint(rect.left+rect.width/2, rect.top+rect.height/2)))
    return {status:'waiting'};
button.click();
return {status:'confirmed', key};
