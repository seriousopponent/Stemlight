# Third-party notices

- Stemlight builds on the proximity and automatic switching work in [AirPods Panel 0.5.1](https://github.com/seriousopponent/airpods-windows/tree/cf08faa759c5a7dd4ebb47744c80830b1652a02f).
- AAP handshakes, listening modes, battery packets, Bluetooth privacy address resolution, identity key layout and the Apple-compatible DeviceID setup were checked against [LibrePods](https://github.com/librepods-org/librepods/tree/89356c08cea3db0b6b54792d9329d09a87cc85fa), licensed under GPL-3.0. Smart Routing field names and idle categories were also checked against [Tether’s Pro 3 captures](https://github.com/zackb/tether/blob/main/docs/BLUETOOTH.md#smart-routing).
- The proximity packet interpretation draws on [MagicPodsCore](https://github.com/steam3d/MagicPodsCore/tree/04af4bdeb5cbdc7cb6eeba9b0acf2076cc6d3c16), licensed under GPL-3.0. Copyright 2020–2026 Aleksandr Maslov (magicpods.app) and Andrei Litvintsev.
- The optional Blender recipe in `tools/render_product.py` accepts a separately obtained product model from [Apple’s AirPods Pro technical specifications](https://www.apple.com/airpods-pro/specs/). The Apple model and frames derived from it are excluded from this repository. Rights in those assets belong to Apple Inc.
- The interface uses [Inter](https://github.com/rsms/inter/tree/v4.1) 4.1 by The Inter Project Authors, bundled as `stemlight/assets/fonts/InterVariable.ttf` under the SIL Open Font License 1.1 (`stemlight/assets/fonts/Inter-OFL.txt`).
- AirPods is a trademark of Apple Inc. Stemlight is independent of Apple.
