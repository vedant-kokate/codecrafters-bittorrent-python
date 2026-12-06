[![progress-banner](https://backend.codecrafters.io/progress/bittorrent/9cfb3db8-ae32-46b0-bde5-26c920f71488)](https://app.codecrafters.io/users/codecrafters-bot?r=2qF)

# BitTorrent client in Python

A BitTorrent client in one file ([`app/main.py`](app/main.py)), about 400 lines, with no torrent library. It reads `.torrent` files and magnet links, asks an HTTP tracker for peers, and talks the peer wire protocol directly over a socket. It checks every piece against its SHA-1 before writing anything to disk.

It was built for the CodeCrafters [Build Your Own BitTorrent](https://app.codecrafters.io/courses/bittorrent/overview) challenge, magnet links included.

```console
$ ./your_program.sh info sample.torrent
Tracker URL: http://bittorrent-test-tracker.codecrafters.io/announce
Length: 92063
Info Hash: d69f91e6b2ae4c542468d1073a71d4ea13879a7f
Piece Length: 32768
Piece Hashes:
e876f67a2a8886e8f36b136726c30fa29703022d
6e2275e604a0766656736e81ff10b55204ad8d35
f00d937a0213df1982bc8d097227ad9e909acc17

$ ./your_program.sh download -o out.txt sample.torrent
Downloaded out.txt
```

## Commands

| Command | What it does |
| --- | --- |
| `decode <bencode>` | Decodes a bencoded value and prints it as JSON |
| `info <file.torrent>` | Prints the tracker, length, info hash and every piece hash |
| `peers <file.torrent>` | Asks the tracker for peers and prints them as `ip:port` |
| `handshake <file.torrent> <ip:port>` | Does the 68-byte handshake with a peer and prints its peer ID |
| `download_piece -o <out> <file.torrent> <index>` | Downloads one piece and checks it |
| `download -o <out> <file.torrent>` | Downloads the whole file |
| `magnet_parse <magnet>` | Pulls the info hash and tracker out of a magnet link |
| `magnet_handshake <magnet>` | Handshakes and negotiates the extension protocol (BEP 10) |
| `magnet_info <magnet>` | Fetches the torrent's metadata from a peer (BEP 9) and prints it |
| `magnet_download_piece` / `magnet_download` | Same as the `.torrent` versions, starting from a magnet link |

## How it works

**Bencode.** The decoder returns the value and also the offset where the value ends. Plain `.torrent` files don't need the offset. The metadata extension does: a `ut_metadata` data message is a bencoded dict followed by raw bytes, and the offset is the only way to know where one stops and the other starts.

**Info hash.** The info hash is the SHA-1 of the `info` dictionary. The code doesn't keep the raw bytes of that dictionary from the file. It decodes the dictionary and encodes it again, sorting keys by their raw bytes as the spec requires, so the bytes come out identical.

**Talking to a peer.** It sends the handshake and checks that the peer replies with the same info hash. It then waits for `bitfield`, sends `interested` and waits for `unchoke`. Pieces are requested in 16 KiB blocks, five requests at a time. Blocks are put back together by `(piece, offset)`, so the order they arrive in doesn't matter.

**Checking pieces.** Every piece is hashed and compared with the 20-byte hash from the torrent before it is written. If any piece fails, the download stops with an error, so it never writes a corrupt file.

**Magnet links.** A magnet link has no file length, so the tracker request sends `left=1`. The handshake sets bit 20 of the reserved bytes to say it supports extensions. The client then sends an extension handshake offering `ut_metadata` and asks the peer for the metadata. The returned metadata is accepted only if its SHA-1 equals the info hash in the magnet link. That hash is what lets the client trust metadata from a peer it has never met.

## Limitations

- It downloads from one peer: the first one the tracker returns.
- Single-file torrents only. It reads `info.length`, not `info.files`.
- It assumes the metadata fits in one 16 KiB block, which is true for small torrents.
- Requests go in batches of five. It waits for the whole batch before sending the next one, instead of keeping five requests in flight all the time.
- It only downloads. It doesn't upload, and it only supports HTTP trackers, not UDP.

## Running it

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14 or newer (see `pyproject.toml`).

```sh
./your_program.sh decode 'd3:foo3:bar5:helloli52ei-7eee'
# {"foo": "bar", "hello": [52, -7]}
```

`sample.torrent` points at the CodeCrafters test tracker. Use it to try `peers` and `download`.
