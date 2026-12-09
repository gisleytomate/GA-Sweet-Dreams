const CACHE = 'ga-pwa-public-v2';
const PUBLIC = ['/static/pwa/offline-sweet.html','/static/pwa/offline-business.html','/static/pwa/sweet-192.png','/static/pwa/business-192.png'];
self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(PUBLIC.map(url => new Request(url,{cache:'reload',credentials:'omit'}))))));
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k.startsWith('ga-pwa-public-') && k !== CACHE).map(k => caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch', e => {
 const r=e.request,u=new URL(r.url); if(r.method!=='GET'||u.origin!==self.location.origin)return;
 if(PUBLIC.includes(u.pathname)&&!u.search){e.respondWith(caches.open(CACHE).then(c=>c.match(u.pathname)).then(x=>x||fetch(r)));return;}
 if(r.mode!=='navigate')return;
 const p=u.pathname.replace(/^\/(sweet-app|business-app)(?=\/|$)/,''); const business=u.pathname.startsWith('/business-app/')||/^\/(business|admin|empleado|editar|eliminar)(\/|$)/.test(p)||['/login','/logout','/agregar'].includes(p);
 e.respondWith(fetch(r).catch(()=>caches.open(CACHE).then(c=>c.match('/static/pwa/offline-'+(business?'business':'sweet')+'.html')).then(x=>x||Response.error())));
});
