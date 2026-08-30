const crypto = require("crypto");
const SQLite3 = require("better-sqlite3");

const keyHex = process.env.ENCRYPTION_KEY;
if (!keyHex || keyHex.length !== 64) {
  console.error("ENCRYPTION_KEY invalid or missing:", keyHex);
  process.exit(1);
}
const key = Buffer.from(keyHex, "hex");
const db = new SQLite3("/home/tony/freellmapi/data/freeapi.db");

try {
  const rows = db.prepare("SELECT * FROM api_keys ORDER BY id").all();
  for (const r of rows) {
    if (!r.encrypted_key || !r.iv || !r.authTag) continue;
    
    try {
      const iv = Buffer.from(r.iv, "hex");
      const authTag = Buffer.from(r.authTag, "hex");
      const ct = Buffer.from(r.encrypted_key, "hex");
      
      const dec = crypto.createDecipheriv("aes-256-gcm", key, iv);
      dec.setAuthTag(authTag);
      const pt = dec.update(ct, "hex", "utf8") + dec.final("utf8");
      
      console.log(JSON.stringify({
        id: r.id, platform: r.platform, label: r.label || null,
        base_url: r.base_url || null,
        enabled: !!r.enabled, status: r.status,
        api_key: pt
      }));
    } catch (e) {
      console.warn(`decrypt failed ${r.platform}:`, e.message);
    }
  }
} finally {
  db.close();
}
