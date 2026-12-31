# easyeda-enhanced-schematic-skill

[简体中文](README.md) | **English**

This skill helps AI agents draw, organize, and review schematics in EasyEDA Pro. The demo uses [easyeda-api-skill](https://github.com/easyeda/easyeda-api-skill) to connect the agent to the editor.

## Demo

<img width="640" height="360" alt="Drawing the AI Remote Debugger schematic in EasyEDA Pro" src="https://github.com/user-attachments/assets/34e1d764-5601-4f6c-b6db-317775c9b86c" />

[AI Remote Debugger by the EDA Course Examples team on OSHWHub](https://oshwhub.com/course-examples/project_ddnrazxm) · [Step-by-step schematic example](references/esp32-s3-debugger-example.md)

## Prerequisites

For the demo, use an AI agent that supports skills and install [EasyEDA Pro](https://lceda.cn/).

1. Install the [run-api-gateway](https://jlc-ext.com/item/oshwhub/run-api-gateway) extension in EasyEDA Pro and enable all options under **External Interaction** (外部交互).
2. Install [easyeda-api-skill](https://github.com/easyeda/easyeda-api-skill) and connect it to `run-api-gateway`.
3. Ask your agent to use Plan mode to prepare a complete project plan before drawing the schematic with `easyeda-enhanced-schematic-skill`.

If you use the EasyEDA Pro desktop CLI, see the [CLI workflow](references/workflow.md) and [single-sheet design guide](references/pin-layout.md) (both in Chinese).

## Features

1. **Batch component lookup** — Retrieve device information for multiple LCSC part numbers with `lib_Device.getByLcscIds()`.
2. **Functional blocks** — Draw color-coded boxes around sections such as the USB interface, microcontroller, and display.
3. **Component placement** — Arrange components within each block with adjustable spacing.
4. **Pin locations** — Read the coordinates of every pin on each component with `getAllPinsByPrimitiveId()`.
5. **Net flags and ports** — Use net flags for power and ground and net ports for signals. The demo places each flag or port 10 schematic units from its pin.
6. **Wiring** — Connect each pin to its flag or port with a short wire.

## Tested Platforms

| Platform | Model |
| --- | --- |
| Codex | gpt-5.6 |
| Hermes | glm-5.2 |
| Claude | opus-4.7 |
| OpenCode | mimo-v2.5-pro |
