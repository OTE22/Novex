// Novex service worker: shows approval notifications. A push carries no data; this worker asks the
// service what is waiting (with the page's sign-in cookie), so file names never pass the push service.
const VERBS = {edit: "Edit", write: "Write", shell: "Run a command", bash: "Run a command", verify: "Run checks"};

function label(item) {
  const tool = String(item.tool || "");
  const short = tool.split("__").pop();
  const verb = VERBS[short] || short || "an action";
  return item.file ? verb + " · " + item.file : verb;
}

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("push", event => {
  event.waitUntil((async () => {
    let pending = [];
    try {
      const res = await fetch("/notifications/pending", {credentials: "same-origin", cache: "no-store"});
      if (res.ok) pending = (await res.json()).pending || [];
    } catch {}
    if (!pending.length) {
      return self.registration.showNotification("Novex", {body: "Notifications are on. Nothing is waiting right now.",
        tag: "novex-idle", icon: "/assets/dashboard/icon-192.png"});
    }
    const first = pending[0];
    const more = pending.length > 1 ? " (+" + (pending.length - 1) + " more)" : "";
    return self.registration.showNotification("Novex needs approval", {
      body: label(first) + more, tag: "novex-approval", renotify: true, requireInteraction: true,
      icon: "/assets/dashboard/icon-192.png", badge: "/assets/dashboard/icon-192.png",
      data: {session: first.session}});
  })());
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const session = event.notification.data?.session;
  const target = session ? "/?session=" + encodeURIComponent(session) + "&approve=1" : "/";
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    for (const client of windows) {
      if (new URL(client.url).origin === self.location.origin && "navigate" in client) {
        await client.focus();
        return client.navigate(target);
      }
    }
    return self.clients.openWindow(target);
  })());
});
