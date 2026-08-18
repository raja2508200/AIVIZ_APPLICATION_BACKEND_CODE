# # from pymodbus.client import ModbusTcpClient

# # PLC_IP = "10.10.5.4"  # Mitsubishi PLC IP
# # PLC_PORT = 502

# # UNIT_ID = 1280          # Slave ID

# # client = ModbusTcpClient(PLC_IP, port=PLC_PORT)
# # client.connect()

# # # Coil address for Y0 (usually 0 or 1 depending on PLC mapping)
# # for i in range(10000):
    
# #     Y0_COIL_ADDRESS = 4 # try 0 or 1

# #     # Turn ON Y0
# #     client.write_coil(1280, True)
# #     print("Y0 ON command sent")




from pymodbus.client import ModbusTcpClient

PLC_IP = "192.168.1.5"
PLC_PORT = 502

client = ModbusTcpClient(PLC_IP, port=PLC_PORT)

# 🔹 Check connection
if not client.connect():
    print("❌ PLC NOT CONNECTED")
else:
    print("✅ PLC CONNECTED")

    Y0_COIL_ADDRESS = 1281
    for i in range(100000000):  # avoid 10000 loop for testing
        try:
            result = client.write_coil(Y0_COIL_ADDRESS,False )

            # 🔹 Check Modbus response
            if result.isError():
                print("❌ Write failed (Modbus error)",result)
            else:
                print("✅ Y0 ON command sent")

        except Exception as e:
            print("❌ Exception:", e)

    client.close()

# from pymodbus.client import ModbusTcpClient

# client = ModbusTcpClient('192.168.1.5', port=502)
# client.connect()

# result = client.read_holding_registers(address=1280, count=10, slave=1)

# if not result.isError():
#     print(f"Register values: {result.registers}")
# else:
#     print(f"Error: {result}")

# client.close()

# from pymodbus.client import ModbusTcpClient
# import time

# PLC_IP = "192.168.1.5"
# PLC_PORT = 502

# HEARTBEAT_REGISTER = 4608
# HEARTBEAT_VALUE = 2
# HEARTBEAT_INTERVAL = 0.5


# def connect_client():
#     client = ModbusTcpClient(
#         host=PLC_IP,
#         port=PLC_PORT,
#         timeout=2
#     )

#     if client.connect():
#         print(f"[PLC] Connected to {PLC_IP}:{PLC_PORT}")
#         return client

#     print(f"[PLC] Failed to connect to {PLC_IP}:{PLC_PORT}")
#     return None


# def heartbeat_loop():
#     client = None

#     while True:
#         try:
#             if client is None:
#                 client = connect_client()

#                 if client is None:
#                     time.sleep(2)
#                     continue

#             result = client.write_register(
#                 address=HEARTBEAT_REGISTER,
#                 value=HEARTBEAT_VALUE
#             )

#             if result.isError():
#                 print(f"[PLC] Write failed: {result}")
#                 client.close()
#                 client = None
#             else:
#                 print(
#                     f"[PLC] Heartbeat -> Register {HEARTBEAT_REGISTER} = "
#                     f"{HEARTBEAT_VALUE}"
#                 )

#         except Exception as e:
#             print(f"[PLC] Exception: {e}")

#             try:
#                 client.close()
#             except:
#                 pass

#             client = None

#         time.sleep(HEARTBEAT_INTERVAL)


# if __name__ == "__main__":
#     heartbeat_loop()