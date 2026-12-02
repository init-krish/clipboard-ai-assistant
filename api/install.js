const crypto = require("crypto");

function safeEqual(a, b) {
  const bufA = Buffer.from(String(a || ""), "utf8");
  const bufB = Buffer.from(String(b || ""), "utf8");
  if (bufA.length !== bufB.length || bufA.length === 0) return false;
  return crypto.timingSafeEqual(bufA, bufB);
}

module.exports = (req, res) => {
  const expectedToken = process.env.INSTALL_TOKEN || "";
  const groqKeys = process.env.GROQ_API_KEYS || "";
  const providedToken = req.query && req.query.t ? String(req.query.t) : "";
  const os = req.query && req.query.os ? String(req.query.os) : "";

  if (!expectedToken || !groqKeys || !safeEqual(providedToken, expectedToken)) {
    res.status(403).setHeader("Content-Type", "text/plain; charset=utf-8");
    res.send("Forbidden");
    return;
  }

  const host = req.headers.host || "cpai-nine.vercel.app";
  const proto = req.headers["x-forwarded-proto"] || "https";
  const baseUrl = `${proto}://${host}`;

  res.setHeader("Content-Type", "text/plain; charset=utf-8");
  res.setHeader("Cache-Control", "no-store, max-age=0");

  if (os === "win") {
    const escapedPs = groqKeys.replace(/'/g, "''");
    res.status(200).send(
      `$env:GROQ_API_KEYS = '${escapedPs}'\nirm "${baseUrl}/install.ps1" | iex\n`
    );
    return;
  }

  if (os === "unix") {
    const escapedSh = groqKeys.replace(/'/g, "'\"'\"'");
    res.status(200).send(
      `#!/usr/bin/env bash\nset -euo pipefail\ncurl -fsSL "${baseUrl}/install.sh" | bash -s -- '${escapedSh}'\n`
    );
    return;
  }

  res.status(400).send("Invalid target");
};
