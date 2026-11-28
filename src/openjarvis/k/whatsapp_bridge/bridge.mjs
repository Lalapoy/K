// K's WhatsApp bridge. JSON lines on stdio.
//   in : {"type":"send","id":"<id>","jid":"<jid>","text":"<text>"}
//   out: {"type":"pairing_code","code":"ABCD-1234"} | {"type":"qr","data":...}
//        {"type":"status","status":"connected"|"disconnected"|"logged_out"}
//        {"type":"me","jid":"<own jid>"}
//        {"type":"message","jid","sender","name","text","id","ts"}
//        {"type":"sent","id"} | {"type":"send_failed","id","message"}
// Receives only; it never sends unless told to by the K daemon, which only
// sends what Owen confirmed out loud (or K's own status notes to Owen).
import makeWASocket, {
  DisconnectReason,
  useMultiFileAuthState,
  fetchLatestBaileysVersion,
} from "@whiskeysockets/baileys";
import pino from "pino";
import readline from "node:readline";

const emit = (e) => process.stdout.write(JSON.stringify(e) + "\n");
const arg = (n) => {
  const i = process.argv.indexOf(n);
  return i > -1 ? process.argv[i + 1] : "";
};
const authDir = arg("--auth-dir") || "./auth";
const phone = (arg("--phone") || "").replace(/\D/g, "");

const { state, saveCreds } = await useMultiFileAuthState(authDir);
const { version } = await fetchLatestBaileysVersion().catch(() => ({}));
let sock = null;
const sentIds = new Set(); // ids of messages K sent, so they aren't read back
const bare = (j) => (j || "").replace(/:\d+@/, "@");
const isSelfChat = (jid) => {
  const mine = [sock?.user?.id, sock?.user?.lid].filter(Boolean).map(bare);
  return mine.includes(bare(jid));
};
let pairingRequested = false;

function start() {
  sock = makeWASocket({
    auth: state,
    version,
    logger: pino({ level: "silent" }),
    printQRInTerminal: false,
    syncFullHistory: false,
    markOnlineOnConnect: false, // don't suppress phone notifications
  });
  sock.ev.on("creds.update", saveCreds);
  sock.ev.on("connection.update", async (u) => {
    const { connection, lastDisconnect, qr } = u;
    if (qr) {
      if (phone && !pairingRequested && !state.creds.registered) {
        pairingRequested = true;
        try {
          const code = await sock.requestPairingCode(phone);
          emit({ type: "pairing_code", code: code.match(/.{1,4}/g).join("-") });
        } catch (e) {
          emit({ type: "error", message: "pairing failed: " + e.message });
        }
      } else if (!phone) {
        emit({ type: "qr", data: qr });
      }
    }
    if (connection === "open") {
      emit({ type: "status", status: "connected" });
      if (sock.user?.id) emit({ type: "me", jid: sock.user.id.replace(/:\d+@/, "@") });
    } else if (connection === "close") {
      const code = lastDisconnect?.error?.output?.statusCode;
      if (code === DisconnectReason.loggedOut) {
        emit({ type: "status", status: "logged_out" });
        process.exit(3);
      }
      emit({ type: "status", status: "disconnected" });
      setTimeout(start, 3000);
    }
  });
  sock.ev.on("messages.upsert", ({ messages, type }) => {
    if (type !== "notify") return;
    for (const m of messages) {
      if (!m.message) continue;
      // Skip our own sends, but keep what Owen types to himself on his phone
      // ("Message yourself"), which arrives as fromMe in his own chat.
      if (m.key.fromMe && (sentIds.has(m.key.id) || !isSelfChat(m.key.remoteJid))) continue;
      const text =
        m.message.conversation || m.message.extendedTextMessage?.text || "";
      if (!text) continue;
      emit({
        type: "message",
        jid: m.key.remoteJid || "",
        sender: m.key.participant || m.key.remoteJid || "",
        name: m.key.fromMe ? "You" : m.pushName || "",
        text,
        id: m.key.id || "",
        ts: Number(m.messageTimestamp) || Math.floor(Date.now() / 1000),
      });
    }
  });
}
start();

readline.createInterface({ input: process.stdin }).on("line", async (line) => {
  let cmd;
  try {
    cmd = JSON.parse(line);
  } catch {
    return emit({ type: "error", message: "bad json" });
  }
  if (cmd.type !== "send") return;
  try {
    if (!sock?.user) throw new Error("not connected");
    const sent = await sock.sendMessage(cmd.jid, { text: cmd.text });
    if (sent?.key?.id) sentIds.add(sent.key.id);
    emit({ type: "sent", id: cmd.id });
  } catch (e) {
    emit({ type: "send_failed", id: cmd.id, message: String(e.message || e) });
  }
});
