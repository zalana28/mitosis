// MITOSIS lab edge: forward the Boxd machine's public port 8080 to the nested
// guest's dashboard port (hostfwd 127.0.0.1:4747). Tiny TCP pipe, no deps.
import net from "node:net";
const LISTEN = Number(process.env.EDGE_PORT || 8080);
const TARGET = Number(process.env.EDGE_TARGET || 4747);
const server = net.createServer((client) => {
  const upstream = net.connect({ host: "127.0.0.1", port: TARGET });
  upstream.on("error", () => client.destroy());
  client.on("error", () => upstream.destroy());
  client.pipe(upstream).pipe(client);
});
server.listen(LISTEN, "0.0.0.0", () => console.log(`edge ${LISTEN} -> 127.0.0.1:${TARGET}`));
