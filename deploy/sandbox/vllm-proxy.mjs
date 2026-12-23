// T42 — proxy loopback mínimo para que el CLI Python de la sandbox llegue al
// vLLM local usando `node` (binario permitido por la política OpenShell).
// Escucha en 127.0.0.1:<puerto libre> y reenvía a http://<host>:<port>.
// Uso: node vllm-proxy.mjs <target-host> <target-port> <ready-file>
import http from "node:http";
import fs from "node:fs";

const [targetHost, targetPort, readyFile] = process.argv.slice(2);
const server = http.createServer((req, res) => {
  let url = req.url || "/";
  if (url.startsWith("http://") || url.startsWith("https://")) {
    try { const u = new URL(url); url = u.pathname + u.search; } catch {}
  }
  const headers = { ...req.headers, host: `${targetHost}:${targetPort}` };
  delete headers["proxy-connection"];
  const opts = { hostname: targetHost, port: Number(targetPort), path: url,
                 method: req.method, headers };
  const upstream = http.request(opts, (pr) => {
    res.writeHead(pr.statusCode || 502, pr.headers);
    pr.pipe(res);
  });
  upstream.on("error", (e) => {
    res.writeHead(502, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: `vllm-proxy: ${e.message}` }));
  });
  req.pipe(upstream);
});
server.listen(0, "127.0.0.1", () => {
  const { port } = server.address();
  fs.writeFileSync(readyFile, String(port));
});
