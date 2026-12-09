"""Pemeriksaan duplikat pada tabel tweets (hanya membaca, tidak menghapus).

Jenis yang diperiksa:
1. tweet_id ganda: seharusnya 0 karena tweet_id adalah primary key;
2. teks sama persis dengan tweet_id berbeda (misalnya salin-tempel atau akun bot);
3. teks sama setelah dinormalisasi ringan (huruf kecil, tanpa URL, mention, dan spasi berlebih),
   misalnya isi sama tetapi tautan atau mention berbeda;
4. satu tweet yang terhubung ke lebih dari satu kebijakan.
"""
import re


_URL = re.compile(r"https?://\S+|www\.\S+")
_MENTION = re.compile(r"@\w+")
_SPACES = re.compile(r"\s+")


def light_normalize(text):
    text = _MENTION.sub(" ", _URL.sub(" ", str(text or "").lower()))
    return _SPACES.sub(" ", text).strip()




