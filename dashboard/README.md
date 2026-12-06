# Zayona dashboard

React + TypeScript + Vite + Tailwind. Served by the backend at http://127.0.0.1:8765/ after `npm run build`.

    npm install
    npm run build      # outputs dist/, served by the backend
    npm test           # unit tests
    npm run dev        # hot-reload on http://127.0.0.1:5173 (proxies the API to :8765)

Navigation uses `#/` hash routes so page paths never collide with API paths.
Model output is rendered as Markdown with no raw HTML, under a strict Content-Security-Policy.
