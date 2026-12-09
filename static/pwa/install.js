(() => {
 const panel=document.getElementById('ga-install'), button=document.getElementById('ga-install-button'), help=document.getElementById('ga-install-help');
 if(!panel||!button)return;
 let promptEvent=null;
 const standalone=matchMedia('(display-mode: standalone)').matches||navigator.standalone;
 if('serviceWorker' in navigator)navigator.serviceWorker.register('/service-worker.js',{scope:'/'}).catch(console.error);
 if(standalone)return;
 panel.hidden=false;
 window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();promptEvent=e;});
 button.addEventListener('click',async()=>{
  if(promptEvent){const p=promptEvent;promptEvent=null;try{await p.prompt();const result=await p.userChoice;if(result.outcome==='accepted')panel.hidden=true;}catch{help.hidden=false;help.textContent='Usa el menú del navegador para instalar.';}return;}
  help.hidden=false;help.textContent=/iPhone|iPad|iPod/.test(navigator.userAgent)?'En Safari: Compartir → Añadir a pantalla de inicio.':'Abre el menú del navegador y selecciona Instalar aplicación o Añadir a pantalla de inicio, si está disponible.';
 });
 document.getElementById('ga-install-close').addEventListener('click',()=>panel.hidden=true);
 window.addEventListener('appinstalled',()=>{panel.hidden=true;promptEvent=null;});
})();
