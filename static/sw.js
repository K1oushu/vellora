self.addEventListener("push", function(event) {
    let data = {};

    if (event.data) {
        data = event.data.json();
    }

    const title = data.title || "VELLORA";
    const options = {
        body: data.body || "Поступил новый заказ!",
        icon: "/static/img/vellora-logo.webp",
        badge: "/static/img/vellora-logo.webp",
        data: {
            url: data.url || "/admin/orders"
        }
    };

    event.waitUntil(
        self.registration.showNotification(title, options)
    );
});

self.addEventListener("notificationclick", function(event) {
    event.notification.close();

    event.waitUntil(
        clients.openWindow(event.notification.data.url)
    );
});
