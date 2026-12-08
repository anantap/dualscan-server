"""Downloads for the iPad: one file as it is, several as one zip.

The page asks for an export and gets a plain link. Files are rendered while Safari downloads
them, one at a time, so neither the stick nor the iPad ever holds a whole roll in memory.
"""
import io
import re
import threading
import urllib.parse
import zipfile

_rendering = threading.Lock()       # one full-size render at a time: the stick has 2 GB


def safe_name(text, fallback="Roll"):
    """A roll name as part of a file name: no slashes or other characters a file system refuses."""
    text = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "-", text).strip(" .")
    return text.encode()[:120].decode(errors="ignore").strip(" .") or fallback


def disposition(name, kind="attachment"):
    """Content-Disposition for any name; headers themselves are limited to Latin-1."""
    plain = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{urllib.parse.quote(name, safe='')}"


class Export:
    """What was asked for, with the edits as they were then.
    `files` is a list of (file name, mime type, function returning the bytes)."""

    def __init__(self, id, title, frames, files, photos):
        self.id = id
        self.frames = frames
        self.files = files
        self.photos = photos            # frame number → function returning a JPEG to look at
        self.name = files[0][0] if len(files) == 1 else f"{title}.zip"
        self.mime = files[0][1] if len(files) == 1 else "application/zip"

    def to_json(self):
        return {"id": self.id, "name": self.name, "count": len(self.files),
                "url": f"/api/exports/{self.id}/{urllib.parse.quote(self.name, safe='')}"}

    def single(self):
        with _rendering:
            return self.files[0][2]()

    def photo(self, number):
        with _rendering:
            return self.photos[number]()

    def zip_chunks(self):
        """The zip, a finished file at a time. Photos don't shrink further, so it only stores them."""
        out = _Spool()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for name, _, make in self.files:
                with _rendering:
                    data = make()
                z.writestr(name, data)
                del data
                yield out.take()
        yield out.take()


class _Spool(io.RawIOBase):
    """Holds only what hasn't been sent yet. zipfile can still go back to fill in a file's size and
    checksum, which some unzippers need to find before the file rather than after it."""

    def __init__(self):
        self.sent = 0
        self.buf = io.BytesIO()

    def writable(self):
        return True

    def seekable(self):
        return True

    def write(self, data):
        return self.buf.write(data)

    def tell(self):
        return self.sent + self.buf.tell()

    def seek(self, pos, whence=0):
        if whence == 0:
            return self.sent + self.buf.seek(pos - self.sent)
        return self.sent + self.buf.seek(pos, whence)

    def take(self):
        data, self.buf = self.buf, io.BytesIO()
        view = data.getbuffer()
        self.sent += len(view)
        return view
