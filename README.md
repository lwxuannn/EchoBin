# EchoBin

**Listen to your waste.**

EchoBin is a smart recycling bin for condo residents. You drop an item in, the bin works out what it is from the **sound of the impact**, and a swing chute sends it to the right bin: glass, metal, plastic, paper, or reject. An admin dashboard shows how well the sorter is doing and how full each bin is.

Built for a hackathon as an AIoT + machine learning project.

> **Team:** [add names here]  
> **Demo video:** [add link here]

## The problem

Recycling only works when materials are separated. In condos, residents mix everything into one chute, and sorting it afterwards is slow and expensive. Cameras and chemical sensors are costly. A microphone costs a few ringgit, and different materials really do sound different when they land on a hard surface.

## How it works

```mermaid
flowchart LR
    A[Item dropped on two acrylic boards] --> B[INMP441 microphone hears the impact]
    B --> C[ESP32-S3 streams audio over Wi-Fi]
    C --> D[Laptop detects the impact and classifies the sound]
    D -->|SORT bin over UDP| E[ESP32 moves the chute and opens the boards]
    E --> F[Item falls into its bin]
    G[5 VL53L0X sensors via TCA9548A] --> H[Bin fullness sent to the laptop]
    H --> I[Admin dashboard and Telegram alert at 80 percent]
    D --> I
```

1. An item lands on two closed acrylic boards. A microphone next to them records the impact.
2. The ESP32 streams the audio to a laptop over Wi-Fi (UDP).
3. The laptop cuts a 1-second clip around the impact, turns it into features (MFCC statistics plus a YAMNet embedding), and classifies it with a logistic regression model.
4. If the model's confidence is below 40%, the item goes to the **reject** bin. Otherwise the laptop sends `SORT <bin>` to the ESP32.
5. The ESP32 swings the chute to the bin, opens both boards for about 3 seconds, closes them, and returns the chute to the centre.
6. Five VL53L0X distance sensors (through a TCA9548A multiplexer) measure how full each bin is. The laptop logs the readings and can send a Telegram alert when a bin reaches 80%.

Bin order, left to right: **glass, metal, plastic, paper, reject**. Plastic is the home position of the chute.

## Results

Measured on **unseen items**: cross-validation where every recording of an item stays entirely in either the training or the test part, with the classes balanced. The training audio was recorded with a phone.

| Task | Accuracy | Chance |
|---|---|---|
| 4 materials (glass, metal, paper, plastic) | **53.4%** | 25% |
| 2 groups: ringing (glass, metal) vs thudding (paper, plastic) | **85.8%** | 50% |

4-class accuracy per material: glass 45%, metal 59%, paper 60%, plastic 49%.

**What this tells us:** sound separates *ringing* items from *thudding* items well, but it struggles inside each pair (glass vs metal, paper vs plastic), because those materials sound alike on a hard plate. A second sensor, such as a load cell for weight, is the proposed next step.

## Status

Update this list before you submit.

- [x] Sound classifier trained and evaluated
- [x] Laptop script: audio receiver, impact detection, classifier, servo commands, logging, Telegram alerts
- [x] ESP32 firmware: microphone streaming, three servos, five bin-level sensors
- [x] Admin dashboard with database
- [ ] Firmware tested on the physical device
- [ ] Model retrained with clips recorded through the ESP32 microphone
- [ ] Servo angles and distance sensors calibrated on the real rig
- [ ] Demo video

## Hardware

| Part | Qty | Purpose |
|---|---:|---|
| ESP32-S3-DevKitC-1 (N8R8) | 1 | Controller, Wi-Fi |
| INMP441 I2S microphone | 1 (+1 spare) | Hears the impact |
| MG996R servo (metal gear) | 3 | Chute, left board, right board |
| VL53L0X distance sensor | 5 | Bin fullness, one per bin |
| TCA9548A I²C multiplexer | 1 | Lets five same-address sensors share one bus |
| 5 V 5 A power supply, 1000 µF capacitors, 5 A fuse | | Servo power |
| Two acrylic boards, swing chute, five small bins | | Mechanism |

Full list with photos: [Hardware Components (BUY).md](Hardware%20Components%20%28BUY%29.md).

**Pin map (ESP32-S3-DevKitC-1)**

| Function | Pins |
|---|---|
| INMP441 | SCK GPIO 4, WS GPIO 5, SD GPIO 6, L/R to GND, VDD to 3V3 |
| Servos | Chute GPIO 15, left board GPIO 16, right board GPIO 17 |
| TCA9548A | SDA GPIO 8, SCL GPIO 9; sensors on mux channels 0 to 4 in bin order |

Power the three servos from the separate 5 V supply, never from the ESP32, and **connect the supply's ground to the ESP32 ground**.

## Repository layout

```
echobin_host.py            Laptop script: monitor, record, live, cmd
esp32_echobin/             ESP32 firmware (Arduino)
  esp32_echobin.ino
  secrets.example.h        Copy to secrets.h and fill in (secrets.h is not committed)
notebooks/
  trash_sound_classifier.ipynb   Training notebook (Google Colab)
model_v2.joblib            Trained model
dashboard/                 Admin dashboard (Streamlit + SQLite), see dashboard/README.md
```

## Getting started

Use **Python 3.12** on the laptop (tick "Add python.exe to PATH" when installing).

### 1. Train or update the model

Open `notebooks/trash_sound_classifier.ipynb` in Google Colab. Put your recordings in Google Drive under `trash_sound/raw/<glass|metal|paper|plastic>/`, run the cells in order, and download the saved `model_v2.joblib` into the repo folder. Audio recordings are kept in Drive, not in this repo.

### 2. Flash the ESP32

1. In the Arduino IDE, install the **esp32** board package (version 3.x) and the libraries **ESP32Servo** and **Adafruit VL53L0X**.
2. Copy `esp32_echobin/secrets.example.h` to `secrets.h` and set your 2.4 GHz Wi-Fi name, password, and the laptop's IPv4 address.
3. Select **ESP32S3 Dev Module** and upload.

### 3. Install the laptop packages

```bash
python -m pip install numpy librosa joblib tensorflow tensorflow-hub scikit-learn==1.6.1
```

The scikit-learn version matches the one that saved the model.

### 4. Check the microphone and record training data

```bash
python echobin_host.py monitor
python echobin_host.py record --label glass --item bottle1
```

Record through the ESP32 microphone on the finished rig, with the same boards and microphone position, so the training sound matches the real sound.

### 5. Calibrate

Do this **before** starting `live`, because both use the same audio port.

```bash
python echobin_host.py cmd "SERVOS 90 90 90"        # left board, right board, chute angles
python echobin_host.py cmd "CAL EMPTY glass"        # bin empty
python echobin_host.py cmd "CAL FULL glass"         # bin full; repeat for every bin
python echobin_host.py cmd TEST                     # visit every bin once
```

The chute angles in the firmware (glass 0°, metal 45°, plastic 90°, paper 135°, reject 180°) are starting values and need adjusting on the real mechanism.

### 6. Run the sorter

```bash
python echobin_host.py live --dry-run     # classify only, servos stay still
python echobin_host.py live               # classify and sort
```

Optional Telegram alerts: set `ECHOBIN_TELEGRAM_BOT_TOKEN` and `ECHOBIN_TELEGRAM_CHAT_ID` in the terminal before `live`. Never put them in the code.

The script writes `detections.csv` and `bin_levels.csv` in the folder it runs from.

### 7. Open the admin dashboard

In a second terminal, in the same folder:

```bash
pip install -r dashboard/requirements.txt
set ECHOBIN_ADMIN_PASSWORD=your-password          # Mac/Linux: export ...
python -m streamlit run dashboard/app.py
```

To try it with fake data first, see [dashboard/README.md](dashboard/README.md).

## Admin dashboard

| Number | Meaning |
|---|---|
| **Success rate** | Drops sorted into a material bin / all drops. It is not accuracy, because the system cannot know what an item really was. |
| **Reject rate** | Drops sent to the reject bin (low confidence) / all drops. |
| **Verified accuracy** | Among drops the admin reviewed, the share that ended up in the correct bin. |

It also shows live fullness for each bin, fullness history, full-bin alerts, and a review page where the admin records the true material of recent drops. Data is stored in a local SQLite database.

## Network ports and commands

| Port | Direction | Content |
|---|---|---|
| 5005 | ESP32 to laptop | Audio: 4-byte sequence number + 16 kHz signed 16-bit samples |
| 5006 | laptop to ESP32 | Commands |
| 5007 | ESP32 to laptop | Telemetry: `LEVEL` and `FULL` lines |

| Command | What it does |
|---|---|
| `SORT <bin>` | Run the full sort cycle for glass, metal, plastic, paper or reject |
| `SERVOS <left> <right> <chute>` | Set the three servo angles (for calibration) |
| `HOME` | Close the boards and return the chute to the centre |
| `TEST` | Visit every bin once |
| `PING` | Reply `PONG` |
| `LEVELS` | Report the current fullness of every bin |
| `CAL EMPTY <bin>`, `CAL FULL <bin>` | Calibrate a bin's distance sensor |

Allow Python through the laptop firewall for UDP ports 5005 and 5007.

## Limitations

- Sound alone cannot reliably tell glass from metal or paper from plastic.
- One item at a time. Several items dropped together are not handled.
- Dirty or wet items are not detected.
- The first model was trained on phone recordings, so accuracy on the real rig will differ until it is retrained with ESP32 recordings.
- The dataset is small. More different items per material is the biggest improvement.

## Future work

- Add a load cell (weight) or a camera to split each sound group into its final material.
- A "dirty item" class, or a camera to spot food residue.
- Cloud database and an online dashboard.
- A robot arm for sorting.
