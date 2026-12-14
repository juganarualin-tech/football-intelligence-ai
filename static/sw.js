const CACHE='football-offline-v61115';
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.add('/static/offline.html')).then(()=>self.skipWaiting())));
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith('football-offline-')&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',e=>{if(e.request.mode==='navigate'&&new URL(e.request.url).origin===self.location.origin){e.respondWith(fetch(e.request).catch(()=>caches.match('/static/offline.html')))}});
