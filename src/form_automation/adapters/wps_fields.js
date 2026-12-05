const rootSelector = '.ksapc-questions-write-container';
const visible = e => e?.getClientRects().length && getComputedStyle(e).visibility === 'visible';
function path(e) {
  const parts = [];
  while (e && e !== document.body) {
    const same = [...e.parentElement.children].filter(x => x.tagName === e.tagName);
    parts.unshift(`${e.tagName.toLowerCase()}:nth-of-type(${same.indexOf(e) + 1})`);
    e = e.parentElement;
  }
  return 'body > ' + parts.join(' > ');
}
const roots = [...document.querySelectorAll(rootSelector)].filter(visible);
const fields = [], issues = [];
for (const q of roots) {
  const select = s => [...q.querySelectorAll(s)].filter(e => e.closest(rootSelector) === q);
  const index = select('.ksapc-question-title-index')[0]?.innerText.trim();
  const parent = q.parentElement.closest(rootSelector);
  const parentIndex = parent?.querySelector('.ksapc-question-title-index')?.innerText.trim();
  const key = parentIndex ? parentIndex + index : index;
  const label = select('.ksapc-question-title-title')[0]?.innerText.trim();
  if (!key || !label) { issues.push('Question title or index missing'); continue; }
  if (select('.ksapc-q-matrix-write').length) {
    if (!roots.some(child => child.parentElement.closest(rootSelector) === q)) issues.push('Matrix children missing');
    continue;
  }
  const required = select('.ksapc-question-title-required').length > 0;
  const image = select('.ksapc-qimage-write')[0];
  const signature = select('.ksapc-signature-uploader-container')[0];
  const location = select('.ksapc-q-address-write')[0];
  const cascade = select('.ksapc-multiSelect-result')[0];
  const dropdown = select('.ksapc-select-write-pull input[role=combobox]')[0];
  const text = select('.ksapc-q-input-write textarea, .ksapc-q-input-write input[type=text]').find(visible);
  const options = select('input[type=checkbox],input[type=radio]').filter(visible);
  let kind = 'unsupported', control = q, populated = false, choices = [];
  if (image || signature) {
    kind = image ? 'file' : 'signature';
    const area = image || signature;
    const uploaded = image ? area.querySelector('.ksapc-file-uploader-picture-card-image-info-name') : null;
    populated = (visible(uploaded) || [...area.querySelectorAll('img')].some(e => visible(e) && e.complete && e.naturalWidth > 0
      && (e.currentSrc.startsWith('https://') || e.currentSrc.startsWith('blob:'))))
      && ![...area.querySelectorAll('[role=progressbar],.ant-progress,[aria-busy=true]')].some(visible);
    populated = !!populated;
  } else if (location) {
    kind = 'location';
  } else if (cascade || dropdown) {
    kind = 'single'; control = cascade || dropdown;
    const selected = cascade?.innerText.trim() || select('.ant-select-selection-item')[0]?.innerText.trim();
    populated = !!selected && selected !== '请选择';
  } else if (text) {
    kind = 'text'; control = text; populated = !!text.value.trim();
  } else if (options.length) {
    kind = options[0].type === 'checkbox' ? 'multi' : 'single'; control = options[0];
    populated = options.some(e => e.checked);
    choices = options.filter(e => !e.disabled).map(e => ({label:e.labels?.[0]?.innerText.trim() || '',selector:path(e)})).filter(e => e.label);
    if (choices.length !== options.length) issues.push('Choice labels or controls incomplete');
  }
  fields.push({key,label,kind,required,selector:path(control),choices,populated,editable:control !== q && !control.disabled && (!control.readOnly || control === dropdown)});
}
if (new Set(fields.map(f => f.key)).size !== fields.length) issues.push('Duplicate question index');
return {fields,complete:!!fields.length && !issues.length,issues};
