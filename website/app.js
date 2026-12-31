'use strict';
const q=(s,root=document)=>root.querySelector(s), qa=(s,root=document)=>Array.from(root.querySelectorAll(s));
let lang=String(navigator.language||'de').toLowerCase().startsWith('de')?'de':'en';try{const remembered=localStorage.getItem('ampi-site-language');if(remembered==='en'||remembered==='de')lang=remembered}catch{}{const asked=new URLSearchParams(location.search).get('lang');if(asked==='en'||asked==='de')lang=asked}
const views={
 overview:{file:'dashboard.jpg',de:['Alle Drucker im Blick.','Status, Fortschritt und wichtige Meldungen deiner gesamten Druckerflotte.'],en:['All your printers at a glance.','Status, progress and important alerts across your printer fleet.']},
 device:{file:'device-panel.jpg',de:['Direkt am virtuellen Bedienpanel.','Temperaturen, Lüfter, Bewegung und Filamentsteuerung – entsprechend den Fähigkeiten des Druckers.'],en:['A virtual device panel.','Temperatures, fans, movement and filament controls according to the printer’s capabilities.']},
 gcode:{file:'gcode-check.jpg',de:['Prüfe deine Datei vor dem Start.','Material- und Profilprüfung helfen, vermeidbare Probleme frühzeitig zu erkennen.'],en:['Check your file before printing.','Material and profile checks help catch preventable issues early.']},
 design:{file:'designs.jpg',de:['Dein Arbeitsbereich, dein Stil.','Neun verschiedene Designs, abgestimmt auf unterschiedliche Displays und Vorlieben.'],en:['Your workspace, your style.','Nine different themes suited to different displays and preferences.']}
};
let currentView='overview',playing=false,copyTimer;
const preview=q('#preview-img'),animate=q('#animate'),animateLabel=q('#animate span:last-child'), tabs=qa('[data-view]');
function updatePreview(){const view=views[currentView];preview.src='assets/'+(playing?'ampi-demo.gif':view.file);preview.alt=view[lang][0];q('#preview-title').textContent=view[lang][0];q('#preview-description').textContent=view[lang][1];animate.disabled=currentView!=='overview';animate.setAttribute('aria-pressed',String(playing));animateLabel.textContent=playing?(lang==='de'?'Animation stoppen':'Stop animation'):(lang==='de'?'Animation starten':'Play animation');q('#preview-panel').setAttribute('aria-labelledby','tab-'+currentView);tabs.forEach(t=>{const selected=t.dataset.view===currentView;t.setAttribute('aria-selected',String(selected));t.tabIndex=selected?0:-1})}
function applyLanguage(newLang){lang=newLang;document.documentElement.lang=lang;document.title=lang==='de'?'AMPI — Deine Drucker. Eine Leitwarte.':'AMPI — Your printers. One control room.';qa('[data-de][data-en]').forEach(el=>{el.textContent=el.dataset[lang]});qa('[data-alt-de][data-alt-en]').forEach(el=>{el.alt=lang==='de'?el.dataset.altDe:el.dataset.altEn});qa('[data-label-de][data-label-en]').forEach(el=>{const label=lang==='de'?el.dataset.labelDe:el.dataset.labelEn;el.setAttribute('aria-label',label);el.title=label});qa('[data-lang]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.lang===lang)));const tour=lang==='de'?'https://youtu.be/AeyfjxqMCLA':'https://youtu.be/oLNlVH4oe10';q('#tour-link').href=tour;q('#video-card').href=tour;q('#video-img').src='assets/video-014-'+lang+'.jpg';q('#video-img').alt=lang==='de'?'AMPI 0.14: Was ist neu & Einrichtung – YouTube-Vorschau':'AMPI 0.14: what\'s new & setup – YouTube preview';q('#spool-video-link').href=lang==='de'?'https://youtu.be/MsozBH2BYew':'https://youtu.be/UW2Cul22lc8';q('#watch-video-link').href=lang==='de'?'https://youtu.be/yNwjJXP6W90':'https://youtu.be/X2BAPu5THcc';q('#n8n-video-link').href=lang==='de'?'https://youtu.be/il0qHSPaf4o':'https://youtu.be/VFsuDoOS_LI';q('#makerworld-link').href='https://makerworld.com/'+lang+'/models/3881319-ampi-traffic-light-mascot-5-moods-multicolor';q('#setup-link').href='https://github.com/apohl23-oss/ampi/blob/main/docs/'+(lang==='de'?'einrichtung.md':'setup.md');q('#kiosk-link').href='https://github.com/apohl23-oss/ampi/blob/main/docs/'+(lang==='de'?'raspberry-pi.de.md#kiosk-ohne-desktop':'raspberry-pi.md#kiosk-without-a-desktop');q('#ai-setup-link').href='https://github.com/apohl23-oss/ampi/blob/main/docs/'+(lang==='de'?'ki-einrichtung.md':'ai-setup.md');q('#docs-link').href='https://github.com/apohl23-oss/ampi/blob/main/'+(lang==='de'?'README.de.md':'README.md');updatePreview();try{localStorage.setItem('ampi-site-language',lang)}catch{}document.dispatchEvent(new CustomEvent('ampi:language',{detail:lang}))}
qa('[data-lang]').forEach(el=>el.addEventListener('click',()=>applyLanguage(el.dataset.lang)));
tabs.forEach((tab,index)=>{tab.addEventListener('click',()=>{currentView=tab.dataset.view;playing=false;updatePreview()});tab.addEventListener('keydown',event=>{let target;if(event.key==='ArrowRight')target=(index+1)%tabs.length;else if(event.key==='ArrowLeft')target=(index+tabs.length-1)%tabs.length;else if(event.key==='Home')target=0;else if(event.key==='End')target=tabs.length-1;else return;event.preventDefault();tabs[target].focus();tabs[target].click()})});
animate.addEventListener('click',()=>{playing=!playing;updatePreview()});
qa('[data-filter]').forEach(btn=>btn.addEventListener('click',()=>{const f=btn.dataset.filter;qa('[data-filter]').forEach(b=>b.setAttribute('aria-pressed',String(b===btn)));qa('[data-category]').forEach(row=>{row.hidden=f!=='all'&&row.dataset.category!==f})}));
const menu=q('.mobile-menu'),nav=q('#primary-nav');function closeMenu(){nav.classList.remove('is-open');menu.setAttribute('aria-expanded','false')}menu.addEventListener('click',()=>{const state=nav.classList.toggle('is-open');menu.setAttribute('aria-expanded',String(state))});qa('#primary-nav a').forEach(a=>a.addEventListener('click',closeMenu));window.addEventListener('keydown',e=>{if(e.key==='Escape')closeMenu()});
q('#copy-command').addEventListener('click',async()=>{const btn=q('#copy-command'),txt=q('#demo-command').textContent;try{if(navigator.clipboard&&navigator.clipboard.writeText){await navigator.clipboard.writeText(txt)}else{const field=document.createElement('textarea');field.value=txt;field.style.position='fixed';field.style.opacity='0';document.body.append(field);field.select();if(!document.execCommand('copy'))throw Error('copy unavailable');field.remove()}btn.textContent=lang==='de'?'Kopiert!':'Copied!';q('#copy-message').textContent=btn.textContent;clearTimeout(copyTimer);copyTimer=setTimeout(()=>btn.textContent=btn.dataset[lang],1600)}catch{q('#copy-message').textContent=lang==='de'?'Bitte markiere den Befehl und kopiere ihn manuell.':'Please select and copy the command manually.';btn.textContent=lang==='de'?'Manuell kopieren':'Copy manually'}});
applyLanguage(lang);

// Release metadata is generated during the GitHub Pages build, not fetched
// directly from GitHub by visitors. If the file is absent or invalid, the
// existing links to GitHub's latest release remain usable.
function validReleaseUrl(value, type) {
  try {
    const url = new URL(value);
    const prefix = '/apohl23-oss/ampi/releases/' + (type === 'asset' ? 'download/' : 'tag/');
    if (url.protocol !== 'https:' || url.hostname !== 'github.com' || url.port || url.username || url.password || !url.pathname.startsWith(prefix)) return null;
    return url.href;
  } catch { return null; }
}
async function loadReleaseMetadata() {
  try {
    const response = await fetch('release.json', { cache: 'no-cache', credentials: 'same-origin' });
    if (!response.ok) return;
    const metadata = await response.json();
    if (!metadata || !/^v?[0-9][0-9A-Za-z.+_-]{0,40}$/.test(metadata.version ?? '')) return;
    const chip = q('#version-chip'), releaseLink = validReleaseUrl(metadata.url, 'release');
    chip.textContent = metadata.version;
    if (releaseLink) {
      chip.href = releaseLink;
      q('#latest-release-link').href = releaseLink;
    }
    const assets = metadata.assets ?? {};
    qa('[data-release-asset]').forEach(card => {
      const url = validReleaseUrl(assets[card.dataset.releaseAsset], 'asset');
      if (url) card.href = url;
      else if (releaseLink) card.href = releaseLink;
    });
  } catch { /* Optional metadata; default links intentionally remain available. */ }
}
loadReleaseMetadata();
