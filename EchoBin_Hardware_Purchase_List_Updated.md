# EchoBin Hardware Purchase List

For Eddie | Tabletop recycling sorter

The photos below were embedded in the source document. Keep the `EchoBin_Hardware_Purchase_List_Updated_assets` folder beside this Markdown file so the photos continue to display.

## Electronics and sensors

| Qty | Item to buy | What to check | Photo |
|---:|---|---|---|
| 1 | ESP32-S3-DevKitC-1 N8R8 development board | Choose the exact N8R8 version. Get pin headers soldered, or buy headers separately. | No photo in source |
| 2 | INMP441 I2S microphone modules | 3.3 V modules with headers. One is the spare. | ![INMP441 microphone module](EchoBin_Hardware_Purchase_List_Updated_assets/image1.png) |
| 3 | MG996R metal-gear positional servos | Two are used and one is the spare. Do not substitute SG90 or MG90S. | ![MG996R servo](EchoBin_Hardware_Purchase_List_Updated_assets/image2.jpeg) |
| 3 | 25T metal servo horns | Confirm they fit the MG996R spline and include screws. | ![25T metal servo horn](EchoBin_Hardware_Purchase_List_Updated_assets/image3.jpeg) |
| 5 | VL53L0X time-of-flight distance sensor breakout modules | Buy complete modules with headers, not bare sensor chips. One sensor is needed per bin. | ![VL53L0X sensor breakout](EchoBin_Hardware_Purchase_List_Updated_assets/image4.jpeg) |
| 1 | TCA9548A 1-to-8 I²C multiplexer breakout | Lets five same-address sensors share the ESP32 I²C pins. The firmware expects the default mux address, `0x70`. | ![TCA9548A multiplexer](EchoBin_Hardware_Purchase_List_Updated_assets/image5.jpeg) |
| 1 set | Screws, nuts, and standoffs, M3 or a size that fits the sensor boards | For fastening the sensor boards to their holders and securing the electronics. Check each board's mounting-hole size before buying. | No photo in source |

## Power and wiring

| Qty | Item to buy | What to check | Photo |
|---:|---|---|---|
| 1 | Regulated 5 V, 5 A DC adapter | 5.5 × 2.1 mm barrel plug, centre-positive. This is the separate supply for the two active servos. Check that the label's polarity diagram shows centre-positive. | ![5 V 5 A adapter](EchoBin_Hardware_Purchase_List_Updated_assets/image6.jpeg)<br>![Adapter polarity label](EchoBin_Hardware_Purchase_List_Updated_assets/image7.png) |
| 1 | 5.5 × 2.1 mm barrel-jack-to-screw-terminal adapter | Needed if the power adapter has a barrel plug and you need screw terminals. Match the jack to the adapter plug so it fits. | ![Barrel jack to screw terminal adapter](EchoBin_Hardware_Purchase_List_Updated_assets/image8.jpeg) |
| 2 | Three-port lever connectors **or** power distribution terminal blocks | Choose one type and buy two: one connector for +5 V and one for GND. Each should be rated for at least 5 A and fit the wire. | ![Lever connector](EchoBin_Hardware_Purchase_List_Updated_assets/image9.jpeg)<br>![Power distribution block](EchoBin_Hardware_Purchase_List_Updated_assets/image10.jpeg) |
| 2 | 1000 µF electrolytic capacitors | 16 V or 25 V; choose 25 V if both are available at a similar price and size. Connect across servo +5 V and GND, observing polarity, near the servo power connections. | No photo in source |
| 1 set | Flexible stranded red and black wire | About 2 m of each. Use 18–20 AWG for the main servo power feed. | ![Red and black stranded wire](EchoBin_Hardware_Purchase_List_Updated_assets/image11.jpeg) |
| 1 | 5 A inline fuse and holder | Recommended protection on the positive servo supply wire. | ![Inline fuse holder](EchoBin_Hardware_Purchase_List_Updated_assets/image12.jpeg) |

## Mechanical parts

| Qty | Item to buy | What to check | Photo |
|---:|---|---|---|
| 1 | Wooden servo stand, about 4 × 4 × 20 cm | For mounting the lower chute servo. | ![Wooden servo mounting block](EchoBin_Hardware_Purchase_List_Updated_assets/image13.jpeg) |
| 6 | Small steel L-brackets, about 30 × 30 mm | For servo mounts and frame supports. Check that they fit the frame. | ![Small steel L-bracket](EchoBin_Hardware_Purchase_List_Updated_assets/image14.png) |
| 5 | Small plastic bins, about 10 cm wide and 15 cm tall | One each for glass, metal, plastic, paper, and reject. | No photo in source |
