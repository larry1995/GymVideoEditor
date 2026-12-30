// Render the unauthenticated health URL offline with the Studio's installed QR encoder.
const { mkdirSync, writeFileSync } = require("node:fs")
const { createRequire } = require("node:module")
const { isIPv4 } = require("node:net")
const { resolve } = require("node:path")

const project = resolve(__dirname, "../..")
const fromWeb = createRequire(resolve(project, "web/package.json"))
const { createElement } = fromWeb("react")
const { renderToStaticMarkup } = fromWeb("react-dom/server")
const { QRCodeSVG } = fromWeb("qrcode.react")
const address = process.argv[2]
if (!isIPv4(address) || !/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(address)) {
  throw new Error("The phone test requires a private IPv4 address.")
}

const server = `http://${address}:4533`
const qr = renderToStaticMarkup(
  createElement(QRCodeSVG, { value: server + "/ping", size: 288, marginSize: 4 }),
)
const directory = resolve(project, ".checks/navidrome")
const output = resolve(directory, "phone.html")
mkdirSync(directory, { recursive: true })
writeFileSync(output, `<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Navidrome phone check</title>
<style>body{font:18px/1.5 system-ui;text-align:center;margin:5vh auto;max-width:36em}</style>
<h1>Check iPhone access</h1>
<p>Scan with Camera on the same trusted Wi-Fi. Safari should show a single dot.</p>
${qr}
<p>Use this server address in Safari or Amperfy after the test</p>
<strong>${server}</strong>
<p>Private Wi-Fi only. HTTP is unencrypted. Use the listener account.</p></html>`)
console.log(`Open this local QR page on the PC: ${output}`)
