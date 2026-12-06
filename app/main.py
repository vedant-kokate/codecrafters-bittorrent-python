import json
import hashlib
import os
import requests
import socket
import sys

# import bencodepy - available if you need it!
# import requests - available if you need it!

# Examples:
#
# - decode_bencode(b"5:hello") -> b"hello"
# - decode_bencode(b"10:hello12345") -> b"hello12345"
def decode_bencode(bencoded_value):
    def decode_at(position):
        if chr(bencoded_value[position]).isdigit():
            colon_index = bencoded_value.find(b":", position)
            if colon_index == -1:
                raise ValueError("Invalid encoded value")
            length = int(bencoded_value[position:colon_index])
            start = colon_index + 1
            end = start + length
            return bencoded_value[start:end], end
        if bencoded_value[position:position + 1] == b"i":
            end = bencoded_value.find(b"e", position)
            if end == -1:
                raise ValueError("Invalid encoded value")
            return int(bencoded_value[position + 1:end]), end + 1
        if bencoded_value[position:position + 1] == b"l":
            values = []
            position += 1
            while position < len(bencoded_value) and bencoded_value[position:position + 1] != b"e":
                value, position = decode_at(position)
                values.append(value)
            if position >= len(bencoded_value):
                raise ValueError("Invalid encoded value")
            return values, position + 1
        if bencoded_value[position:position + 1] == b"d":
            values = {}
            position += 1
            while position < len(bencoded_value) and bencoded_value[position:position + 1] != b"e":
                key, position = decode_at(position)
                if not isinstance(key, bytes):
                    raise ValueError("Dictionary keys must be strings")
                value, position = decode_at(position)
                values[key.decode()] = value
            if position >= len(bencoded_value):
                raise ValueError("Invalid encoded value")
            return values, position + 1
        raise ValueError("Invalid encoded value")

    return decode_at(0)[0]


def encode_bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, list):
        return b"l" + b"".join(encode_bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda item: item[0].encode())
        return b"d" + b"".join(
            encode_bencode(key.encode()) + encode_bencode(item)
            for key, item in items
        ) + b"e"
    raise TypeError(f"Unsupported bencode value: {type(value)}")


def main():
    command = sys.argv[1]

    # You can use print statements as follows for debugging, they'll be visible when running tests.
    print("Logs from your program will appear here!", file=sys.stderr)

    if command == "decode":
        bencoded_value = sys.argv[2].encode()
        # json.dumps() can't handle bytes, but bencoded "strings" need to be
        # bytestrings since they might contain non utf-8 characters.
        #
        # Let's convert them to strings for printing to the console.
        def bytes_to_str(data):
            if isinstance(data, bytes):
                return data.decode()

            raise TypeError(f"Type not serializable: {type(data)}")

        # TODO: Uncomment the code below to pass the first stage
        print(json.dumps(decode_bencode(bencoded_value), default=bytes_to_str))
    elif command == "info":
        with open(sys.argv[2], "rb") as torrent_file:
            torrent = decode_bencode(torrent_file.read())
        print(f"Tracker URL: {torrent['announce'].decode()}")
        print(f"Length: {torrent['info']['length']}")
        info_hash = hashlib.sha1(encode_bencode(torrent["info"])).hexdigest()
        print(f"Info Hash: {info_hash}")
        print(f"Piece Length: {torrent['info']['piece length']}")
        print("Piece Hashes:")
        pieces = torrent["info"]["pieces"]
        for offset in range(0, len(pieces), 20):
            print(pieces[offset:offset + 20].hex())
    elif command == "peers":
        with open(sys.argv[2], "rb") as torrent_file:
            torrent = decode_bencode(torrent_file.read())
        info = torrent["info"]
        info_hash = hashlib.sha1(encode_bencode(info)).digest()
        response = requests.get(
            torrent["announce"].decode(),
            params={
                "info_hash": info_hash,
                "peer_id": b"-PC0001-123456789012",
                "port": 6881,
                "uploaded": 0,
                "downloaded": 0,
                "left": info["length"],
                "compact": 1,
            },
            timeout=30,
        )
        response.raise_for_status()
        peers = decode_bencode(response.content)["peers"]
        for offset in range(0, len(peers), 6):
            peer = peers[offset:offset + 6]
            ip = ".".join(str(byte) for byte in peer[:4])
            port = int.from_bytes(peer[4:], "big")
            print(f"{ip}:{port}")
    elif command == "handshake":
        with open(sys.argv[2], "rb") as torrent_file:
            torrent = decode_bencode(torrent_file.read())
        info_hash = hashlib.sha1(encode_bencode(torrent["info"])).digest()
        host, port = sys.argv[3].rsplit(":", 1)
        handshake = b"\x13BitTorrent protocol" + b"\x00" * 8 + info_hash + os.urandom(20)
        with socket.create_connection((host, int(port)), timeout=30) as peer_socket:
            peer_socket.sendall(handshake)
            response = bytearray()
            while len(response) < 68:
                chunk = peer_socket.recv(68 - len(response))
                if not chunk:
                    raise ConnectionError("Peer closed before completing the handshake")
                response.extend(chunk)
        if response[0] != 19 or response[1:20] != b"BitTorrent protocol":
            raise ValueError("Invalid peer handshake")
        if response[28:48] != info_hash:
            raise ValueError("Peer handshake info hash does not match the torrent")
        print(f"Peer ID: {response[48:68].hex()}")
    else:
        raise NotImplementedError(f"Unknown command {command}")


if __name__ == "__main__":
    main()
