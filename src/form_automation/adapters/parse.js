const profile=arguments[0];
const visible=e=>e && e.getClientRects().length>0 && getComputedStyle(e).visibility!=='hidden';
function path(e){
 const unstable=/^(?:rc_select_|react-select-|:r)/i.test(e.id||'');
 if(e.id && !unstable && document.querySelectorAll('#'+CSS.escape(e.id)).length===1)return '#'+CSS.escape(e.id);
 const bits=[];for(let n=e;n&&n.nodeType===1;n=n.parentElement){
 let s=n.tagName.toLowerCase();const siblings=n.parentElement?[...n.parentElement.children].filter(c=>c.tagName===n.tagName):[];
 if(siblings.length>1)s+=`:nth-of-type(${siblings.indexOf(n)+1})`;bits.unshift(s);
 if(n===document.body)break;}return bits.join(' > ');
}
let roots=[...document.querySelectorAll(profile.field_selector||'[data-field]')].filter(visible);
let nativeFallback=false;
if(!roots.length&&profile.native_fallback!==false){
 nativeFallback=true;
 roots=[...document.querySelectorAll('form input:not([type=hidden]):not([type=submit]):not([type=button]),form textarea,form select')].filter(visible);
 roots=[...new Set(roots.map(e=>['radio','checkbox'].includes(e.type)?(e.closest('fieldset')||e):e))];
}
const fields=[];const covered=new Set();let index=0;
for(const root of roots){
 const controlSelector='input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select,[contenteditable=true]';
 const controls=root.matches(controlSelector)?[root]:[...root.querySelectorAll(controlSelector)].filter(visible);
 const ariaRadios=[...root.querySelectorAll('[role=radio]')].filter(visible);
 let c=controls[0];
 for(const input of root.matches(controlSelector)?[root]:root.querySelectorAll(controlSelector))covered.add(input);
 let label=root.querySelector(profile.label_selector||'legend,[data-label],label')?.innerText?.trim();
 if(!label&&c?.id)label=[...document.querySelectorAll('label')].find(l=>l.htmlFor===c.id)?.innerText?.trim();
 label=label||root.getAttribute('aria-label')||c?.getAttribute('aria-label')||c?.getAttribute('placeholder')||`unlabelled-${index+1}`;
 let kind='unsupported', choices=[];
 if(root.querySelector('[role=combobox]'))kind='single';
 if(ariaRadios.length){
  kind='single';
  c=ariaRadios[0];
  choices=ariaRadios.filter(e=>e.getAttribute('aria-disabled')!=='true').map(e=>({
    label:(e.innerText||e.getAttribute('aria-label')||'').trim(),
    selector:path(e),
    value:e.getAttribute('data-value')||''
  }));
 }else if(c){
  if(c.tagName==='SELECT'){
   kind=c.multiple?'multi':'single';
   choices=[...c.options].filter(o=>!o.disabled && o.value!=='').map(o=>({label:o.label.trim(),selector:path(c),value:o.value}));
  }else if(controls.every(e=>e.type==='radio'||e.type==='checkbox')){
   kind=controls.some(e=>e.type==='checkbox')?'multi':'single';
   choices=controls.filter(e=>!e.disabled).map(e=>({label:(e.labels?.[0]?.innerText||e.getAttribute('aria-label')||e.value).trim(),selector:path(e),value:e.value}));
  }else if(c.type==='file'){kind='file';}
  else if(!['checkbox','radio','file','password'].includes(c.type)&&!root.querySelector('[role=combobox]'))kind='text';
 }
 if(root.querySelector('.form-sign-empty,canvas')||/签名/.test(label))kind='signature';
 if(/定位|地理位置/.test(label))kind='location';
 if(root.getAttribute('data-type')==='fileimage'||root.querySelector('.form-file-image-default'))kind='file';
 let required=null;
 if(c?.required||root.getAttribute('aria-required')==='true'||root.querySelector('[aria-required=true],'+(profile.required_selector||'[data-required=true]')))required=true;
 else if(nativeFallback||profile.required_absence_means_optional===true)required=false;
 const requiredPrefix=profile.required_label_prefix;
 if(required!==true&&requiredPrefix&&label?.trim().startsWith(requiredPrefix)){
  required=true;
  label=label.trim().slice(requiredPrefix.length).trim();
 }
 const combo=root.querySelector('[role=combobox]');
 const selector=combo?path(combo):c?path(c):path(root);
 fields.push({key:root.getAttribute('data-qid')||root.getAttribute('data-field')||c?.name||`field-${++index}`,label,kind,required,selector,choices,
 editable:combo?combo.getAttribute('aria-disabled')!=='true':!!c&&!c.disabled&&!c.readOnly, populated:ariaRadios.length?ariaRadios.some(e=>e.getAttribute('aria-checked')==='true'):(!!c&&(c.type==='checkbox'||c.type==='radio'?c.checked:!!c.value))});
}
const uncovered=[...document.querySelectorAll('form input:not([type=hidden]):not([type=submit]):not([type=button]),form textarea,form select')].filter(e=>visible(e)&&!covered.has(e));
return {fields,complete:roots.length>0&&uncovered.length===0,issues:uncovered.length?['Unmapped visible controls']:roots.length?[]:['No supported form fields found']};
