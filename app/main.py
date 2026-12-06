import json
import hashlib
import os
import requests
import socket
import sys
from urllib.parse import parse_qs, urlparse

# import bencodepy - available if you need it!
# import requests - available if you need it!

# Examples:
#
# - decode_bencode(b"5:hello") -> b"hello"
# - decode_bencode(b"10:hello12345") -> b"hello12345"
def decode_bencode_with_offset(bencoded_value):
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

    return decode_at(0)


def decode_bencode(bencoded_value):
    return decode_bencode_with_offset(bencoded_value)[0]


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


def recv_exact(connection, length):
    data = bytearray()
    while len(data) < length:
        chunk = connection.recv(length - len(data))
        if not chunk:
            raise ConnectionError("Peer closed the connection unexpectedly")
        data.extend(chunk)
    return bytes(data)


def read_peer_message(connection):
    length = int.from_bytes(recv_exact(connection, 4), "big")
    if length == 0:
        return None, b""
    message = recv_exact(connection, length)
    return message[0], message[1:]


def request_peers(tracker_url, info_hash, peer_id, left):
    response = requests.get(
        tracker_url,
        params={
            "info_hash": info_hash,
            "peer_id": peer_id,
            "port": 6881,
            "uploaded": 0,
            "downloaded": 0,
            "left": left,
            "compact": 1,
        },
        timeout=30,
    )
    response.raise_for_status()
    return decode_bencode(response.content)["peers"]


def request_tracker_peers(torrent, peer_id):
    info = torrent["info"]
    info_hash = hashlib.sha1(encode_bencode(info)).digest()
    return request_peers(torrent["announce"].decode(), info_hash, peer_id, info["length"])


def parse_magnet_link(magnet_link):
    query = parse_qs(urlparse(magnet_link).query)
    xt = query.get("xt", [""])[0]
    prefix = "urn:btih:"
    if not xt.startswith(prefix):
        raise ValueError("Magnet link is missing a v1 info hash")
    info_hash = bytes.fromhex(xt[len(prefix):])
    if len(info_hash) != 20:
        raise ValueError("The v1 info hash must be 20 bytes")
    trackers = query.get("tr", [])
    return info_hash, trackers[0] if trackers else None


def perform_handshake(connection, info_hash, peer_id, supports_extensions=False):
    reserved = (1 << 20).to_bytes(8, "big") if supports_extensions else b"\x00" * 8
    handshake = b"\x13BitTorrent protocol" + reserved + info_hash + peer_id
    connection.sendall(handshake)
    response = recv_exact(connection, 68)
    if response[0] != 19 or response[1:20] != b"BitTorrent protocol":
        raise ValueError("Invalid peer handshake")
    if response[28:48] != info_hash:
        raise ValueError("Peer handshake info hash does not match the torrent")
    supports_extensions = bool(int.from_bytes(response[20:28], "big") & (1 << 20))
    return response[48:68], supports_extensions


def perform_magnet_peer_exchange(info_hash, tracker_url, peer_id, request_metadata=False):
    peers = request_peers(tracker_url, info_hash, peer_id, 1)
    if not peers:
        raise ValueError("Tracker returned no peers")
    host = ".".join(str(byte) for byte in peers[:4])
    port = int.from_bytes(peers[4:6], "big")
    metadata_extension_id = None
    metadata = None
    local_metadata_extension_id = 1

    with socket.create_connection((host, port), timeout=30) as peer_socket:
        remote_peer_id, peer_supports_extensions = perform_handshake(
            peer_socket, info_hash, peer_id, supports_extensions=True
        )
        while True:
            message_id, _ = read_peer_message(peer_socket)
            if message_id == 5:
                break

        if peer_supports_extensions:
            payload = b"\x00" + encode_bencode(
                {"m": {"ut_metadata": local_metadata_extension_id}}
            )
            extension_message = (len(payload) + 1).to_bytes(4, "big") + b"\x14" + payload
            peer_socket.sendall(extension_message)
            while True:
                message_id, payload = read_peer_message(peer_socket)
                if message_id == 20 and payload[:1] == b"\x00":
                    extension_handshake = decode_bencode(payload[1:])
                    metadata_extension_id = extension_handshake["m"]["ut_metadata"]
                    break

            if request_metadata:
                if metadata_extension_id is None:
                    raise ValueError("Peer did not advertise ut_metadata")
                payload = bytes([metadata_extension_id]) + encode_bencode(
                    {"msg_type": 0, "piece": 0}
                )
                peer_socket.sendall(
                    (len(payload) + 1).to_bytes(4, "big") + b"\x14" + payload
                )
                while True:
                    message_id, payload = read_peer_message(peer_socket)
                    if message_id != 20 or payload[:1] != bytes([local_metadata_extension_id]):
                        continue
                    header, header_length = decode_bencode_with_offset(payload[1:])
                    if header["msg_type"] == 2:
                        raise ValueError("Peer rejected the metadata request")
                    if header["msg_type"] != 1 or header["piece"] != 0:
                        continue
                    metadata = payload[1 + header_length:]
                    if len(metadata) != header["total_size"]:
                        raise ValueError("Peer returned metadata with an invalid size")
                    if hashlib.sha1(metadata).digest() != info_hash:
                        raise ValueError("Metadata info hash does not match the magnet link")
                    break
        elif request_metadata:
            raise ValueError("Peer does not support extensions")

    return remote_peer_id, metadata_extension_id, metadata, peers[:6]


def download_pieces_from_peer(torrent, peer, peer_id, piece_indices):
    info = torrent["info"]
    piece_length = info["piece length"]
    piece_hashes = info["pieces"]
    piece_count = len(piece_hashes) // 20
    piece_indices = list(piece_indices)
    piece_sizes = {}
    expected_hashes = {}
    block_requests = []
    for piece_index in piece_indices:
        if piece_index < 0 or piece_index >= piece_count:
            raise ValueError("Piece index is out of range")
        piece_size = min(piece_length, info["length"] - piece_index * piece_length)
        piece_sizes[piece_index] = piece_size
        expected_hashes[piece_index] = piece_hashes[piece_index * 20:(piece_index + 1) * 20]
        for begin in range(0, piece_size, 16 * 1024):
            block_requests.append((piece_index, begin, min(16 * 1024, piece_size - begin)))

    info_hash = hashlib.sha1(encode_bencode(info)).digest()
    host = ".".join(str(byte) for byte in peer[:4])
    port = int.from_bytes(peer[4:6], "big")

    with socket.create_connection((host, port), timeout=30) as connection:
        perform_handshake(connection, info_hash, peer_id)
        while True:
            message_id, _ = read_peer_message(connection)
            if message_id == 5:
                break

        connection.sendall(b"\x00\x00\x00\x01\x02")
        while True:
            message_id, _ = read_peer_message(connection)
            if message_id == 1:
                break

        blocks = {piece_index: {} for piece_index in piece_indices}
        for offset in range(0, len(block_requests), 5):
            batch = block_requests[offset:offset + 5]
            pending = {}
            requests = []
            for piece_index, begin, block_length in batch:
                pending[(piece_index, begin)] = block_length
                requests.append(
                    b"\x00\x00\x00\x0d\x06"
                    + piece_index.to_bytes(4, "big")
                    + begin.to_bytes(4, "big")
                    + block_length.to_bytes(4, "big")
                )
            connection.sendall(b"".join(requests))
            while pending:
                message_id, payload = read_peer_message(connection)
                if message_id != 7 or len(payload) < 8:
                    continue
                received_index = int.from_bytes(payload[:4], "big")
                received_begin = int.from_bytes(payload[4:8], "big")
                block = payload[8:]
                key = (received_index, received_begin)
                if key not in pending:
                    continue
                if len(block) != pending.pop(key):
                    raise ValueError("Peer returned a block with an invalid length")
                blocks[received_index][received_begin] = block

    pieces = {}
    for piece_index in piece_indices:
        piece = b"".join(
            blocks[piece_index][begin]
            for begin in range(0, piece_sizes[piece_index], 16 * 1024)
        )
        if hashlib.sha1(piece).digest() != expected_hashes[piece_index]:
            raise ValueError("Downloaded piece failed SHA-1 verification")
        pieces[piece_index] = piece
    return pieces


def download_piece_from_peer(torrent, peer, peer_id, piece_index):
    return download_pieces_from_peer(torrent, peer, peer_id, [piece_index])[piece_index]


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
        peers = request_tracker_peers(torrent, os.urandom(20))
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
        peer_id = os.urandom(20)
        with socket.create_connection((host, int(port)), timeout=30) as peer_socket:
            remote_peer_id, _ = perform_handshake(peer_socket, info_hash, peer_id)
        print(f"Peer ID: {remote_peer_id.hex()}")
    elif command == "download_piece":
        if sys.argv[2] != "-o":
            raise ValueError("Expected -o <output_path>")
        output_path = sys.argv[3]
        with open(sys.argv[4], "rb") as torrent_file:
            torrent = decode_bencode(torrent_file.read())
        piece_index = int(sys.argv[5])
        peer_id = os.urandom(20)
        peers = request_tracker_peers(torrent, peer_id)
        if not peers:
            raise ValueError("Tracker returned no peers")
        piece = download_piece_from_peer(torrent, peers[:6], peer_id, piece_index)
        with open(output_path, "wb") as piece_file:
            piece_file.write(piece)
        print(f"Piece {piece_index} downloaded to {output_path}")
    elif command == "download":
        if sys.argv[2] != "-o":
            raise ValueError("Expected -o <output_path>")
        output_path = sys.argv[3]
        with open(sys.argv[4], "rb") as torrent_file:
            torrent = decode_bencode(torrent_file.read())
        peer_id = os.urandom(20)
        peers = request_tracker_peers(torrent, peer_id)
        if not peers:
            raise ValueError("Tracker returned no peers")
        piece_count = len(torrent["info"]["pieces"]) // 20
        pieces = download_pieces_from_peer(torrent, peers[:6], peer_id, range(piece_count))
        with open(output_path, "wb") as output_file:
            output_file.write(b"".join(pieces[index] for index in range(piece_count)))
        print(f"Downloaded {output_path}")
    elif command == "magnet_parse":
        info_hash, tracker_url = parse_magnet_link(sys.argv[2])
        if tracker_url:
            print(f"Tracker URL: {tracker_url}")
        print(f"Info Hash: {info_hash.hex()}")
    elif command == "magnet_handshake":
        info_hash, tracker_url = parse_magnet_link(sys.argv[2])
        if tracker_url is None:
            raise ValueError("Magnet link is missing a tracker URL")
        peer_id = os.urandom(20)
        remote_peer_id, metadata_extension_id, _, _ = perform_magnet_peer_exchange(
            info_hash, tracker_url, peer_id
        )
        print(f"Peer ID: {remote_peer_id.hex()}")
        if metadata_extension_id is not None:
            print(f"Peer Metadata Extension ID: {metadata_extension_id}")
    elif command == "magnet_info":
        info_hash, tracker_url = parse_magnet_link(sys.argv[2])
        if tracker_url is None:
            raise ValueError("Magnet link is missing a tracker URL")
        _, _, metadata, _ = perform_magnet_peer_exchange(
            info_hash, tracker_url, os.urandom(20), request_metadata=True
        )
        info = decode_bencode(metadata)
        print(f"Tracker URL: {tracker_url}")
        print(f"Length: {info['length']}")
        print(f"Info Hash: {info_hash.hex()}")
        print(f"Piece Length: {info['piece length']}")
        print("Piece Hashes:")
        for offset in range(0, len(info["pieces"]), 20):
            print(info["pieces"][offset:offset + 20].hex())
    elif command == "magnet_download_piece":
        if sys.argv[2] != "-o":
            raise ValueError("Expected -o <output_path>")
        output_path = sys.argv[3]
        info_hash, tracker_url = parse_magnet_link(sys.argv[4])
        if tracker_url is None:
            raise ValueError("Magnet link is missing a tracker URL")
        piece_index = int(sys.argv[5])
        peer_id = os.urandom(20)
        _, _, metadata, peer = perform_magnet_peer_exchange(
            info_hash, tracker_url, peer_id, request_metadata=True
        )
        torrent = {"info": decode_bencode(metadata)}
        piece = download_piece_from_peer(torrent, peer, peer_id, piece_index)
        with open(output_path, "wb") as piece_file:
            piece_file.write(piece)
        print(f"Piece {piece_index} downloaded to {output_path}")
    elif command == "magnet_download":
        if sys.argv[2] != "-o":
            raise ValueError("Expected -o <output_path>")
        output_path = sys.argv[3]
        info_hash, tracker_url = parse_magnet_link(sys.argv[4])
        if tracker_url is None:
            raise ValueError("Magnet link is missing a tracker URL")
        peer_id = os.urandom(20)
        _, _, metadata, peer = perform_magnet_peer_exchange(
            info_hash, tracker_url, peer_id, request_metadata=True
        )
        torrent = {"info": decode_bencode(metadata)}
        piece_count = len(torrent["info"]["pieces"]) // 20
        pieces = download_pieces_from_peer(torrent, peer, peer_id, range(piece_count))
        with open(output_path, "wb") as output_file:
            output_file.write(b"".join(pieces[index] for index in range(piece_count)))
        print(f"Downloaded {output_path}")
    else:
        raise NotImplementedError(f"Unknown command {command}")


if __name__ == "__main__":
    main()
