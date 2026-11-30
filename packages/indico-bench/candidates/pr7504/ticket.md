# Add a button which generates a QR code for an event with the Indico logo inside the QR code

The library we use to generate QR codes can already do that: https://github.com/lincolnloop/python-qrcode/issues/347#issuecomment-1818499101

Depending on the error correction settings, the URL length and the image size, the QR code might not be readable anymore. We should make sure we only generate QR codes that can be read correctly.
