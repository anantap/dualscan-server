"""A Ulanzi Dial made of software (Google's Bumble) on a virtual Bluetooth controller, for bluetooth-linux.sh.

    fake_dial.py TRANSPORT FOLDER

Linux's Bluetooth gets TRANSPORT (vhci). A file in FOLDER/ask is something for the Dial to do; it moves
to FOLDER/done afterwards. It sends what the real one was recorded sending.
"""
import asyncio
import os
import sys

from bumble import hci
from bumble.controller import Controller
from bumble.core import AdvertisingData
from bumble.device import Device
from bumble.gatt import (GATT_DEVICE_INFORMATION_SERVICE, GATT_HID_CONTROL_POINT_CHARACTERISTIC,
                         GATT_HID_INFORMATION_CHARACTERISTIC, GATT_HUMAN_INTERFACE_DEVICE_SERVICE,
                         GATT_PNP_ID_CHARACTERISTIC, GATT_PROTOCOL_MODE_CHARACTERISTIC, GATT_REPORT_CHARACTERISTIC,
                         GATT_REPORT_MAP_CHARACTERISTIC, GATT_REPORT_REFERENCE_DESCRIPTOR, Characteristic,
                         CharacteristicValue, Descriptor, Service)
from bumble.host import Host
from bumble.link import LocalLink
from bumble.transport import open_transport

KEYBOARD = "05010906a1018501050719e029e71500250175019508810295017508810195067508150026ff000507190029ff8100c0"
MEDIA = "050c0901a1018502150026ff0319002aff03751095018100c0"
SECURE = Characteristic.READ_REQUIRES_ENCRYPTION
P = Characteristic.Properties


def report(number, size):
    return Characteristic(GATT_REPORT_CHARACTERISTIC, P.READ | P.NOTIFY, SECURE, bytes(size),
                          [Descriptor(GATT_REPORT_REFERENCE_DESCRIPTOR, Descriptor.READABLE, bytes([number, 1]))])


async def main(transport, folder):
    link = LocalLink()
    async with await open_transport(transport) as linux:
        Controller("linux", host_source=linux.source, host_sink=linux.sink, link=link)
        dial = Device(name="Ulanzi Dial", address=hci.Address("F0:F1:F2:F3:F4:F5"), host=Host())
        dial.host.controller = Controller("dial", link=link)
        keys, media = report(1, 8), report(2, 2)
        dial.add_services([
            Service(GATT_DEVICE_INFORMATION_SERVICE, [
                Characteristic(GATT_PNP_ID_CHARACTERISTIC, P.READ, Characteristic.READABLE, bytes.fromhex("02f1ff82000100"))]),
            Service(GATT_HUMAN_INTERFACE_DEVICE_SERVICE, [
                Characteristic(GATT_PROTOCOL_MODE_CHARACTERISTIC, P.READ | P.WRITE_WITHOUT_RESPONSE,
                               Characteristic.READABLE | Characteristic.WRITEABLE, bytes([1])),
                Characteristic(GATT_HID_INFORMATION_CHARACTERISTIC, P.READ, Characteristic.READABLE, bytes.fromhex("11010003")),
                Characteristic(GATT_HID_CONTROL_POINT_CHARACTERISTIC, P.WRITE_WITHOUT_RESPONSE, Characteristic.WRITEABLE,
                               CharacteristicValue(write=lambda *a: None)),
                Characteristic(GATT_REPORT_MAP_CHARACTERISTIC, P.READ, Characteristic.READABLE, bytes.fromhex(KEYBOARD + MEDIA)),
                keys, media])])
        dial.advertising_data = bytes(AdvertisingData([
            (AdvertisingData.FLAGS, bytes([0x05])),
            (AdvertisingData.COMPLETE_LOCAL_NAME, b"Ulanzi Dial"),
            (AdvertisingData.COMPLETE_LIST_OF_16_BIT_SERVICE_CLASS_UUIDS, bytes.fromhex("1218")),
            (AdvertisingData.APPEARANCE, bytes.fromhex("c003"))]))
        await dial.power_on()

        async def send(characteristic, data, wait=0.02):
            characteristic.value = bytes(data)
            await dial.notify_subscribers(characteristic)
            await asyncio.sleep(wait)

        async def media_key(usage, hold=0.1):
            await send(media, [usage, 0], hold)
            await send(media, [0, 0])

        async def combo(modifiers, usage, during=None):
            await send(keys, [modifiers] + [0] * 7)
            await send(keys, [modifiers, 0, usage] + [0] * 5, 0.1)
            if during:
                await during()
            await send(keys, [0, 0, usage] + [0] * 5)
            await send(keys, [0] * 8)

        async def turn():
            for usage in (0xe9, 0xe9, 0xea):
                await media_key(usage, 0.01)

        async def use():
            await turn()
            await media_key(0xe2, 0.01)
            await media_key(0xb6)
            await media_key(0xb5, 1)
            await combo(8, 0x19)
            await combo(8, 0x06, turn)
            await combo(10, 0x1d)
            await combo(8, 0x1d)
            await media_key(0xcd)
            await media_key(0xcd)

        async def off():
            await dial.stop_advertising()
            for connection in list(dial.connections.values()):
                await connection.disconnect()

        actions = {"on": lambda: dial.start_advertising(auto_restart=True), "use": use, "off": off}
        print("The Dial is there.", flush=True)
        while True:
            for name in os.listdir(folder + "/ask"):
                print("dial:", name, flush=True)
                await actions[name]()
                os.rename(f"{folder}/ask/{name}", f"{folder}/done/{name}")
            await asyncio.sleep(0.1)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
