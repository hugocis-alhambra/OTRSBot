/* CSRF — inyecta X-CSRFToken en todas las peticiones fetch mutantes */
(function () {
    var _fetch = window.fetch;
    window.fetch = function (url, opts) {
        opts = opts || {};
        var method = (opts.method || "GET").toUpperCase();
        if (["POST", "PUT", "PATCH", "DELETE"].indexOf(method) !== -1) {
            var match = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
            if (match) {
                var h = new Headers(opts.headers || {});
                h.set("X-CSRFToken", decodeURIComponent(match[1]));
                opts.headers = h;
            }
        }
        return _fetch.call(this, url, opts);
    };
})();
