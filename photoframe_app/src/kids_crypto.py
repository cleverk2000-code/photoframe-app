"""Ephemeral encrypted review transport; plaintext stays in HA and Dot."""
import base64, binascii, json, os, re
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ALGORITHM="RSA-OAEP-256+A256GCM"
WRAP=padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None)
FIELDS={"version","alg","challenge","encrypted_key","nonce","ciphertext"}

def associated(direction,challenge):
    if not isinstance(challenge,str) or not re.fullmatch(r"[a-f0-9]{32}",challenge):
        raise ValueError("보안 요청 식별자를 확인하세요.")
    return ("PhotoFrame-Kidsnote-v1:"+direction+":"+challenge).encode("ascii")

def public_key(value):
    if not isinstance(value,str) or not 450<=len(value)<=900 or not value.startswith("-----BEGIN PUBLIC KEY-----"):
        raise ValueError("RSA 공개 키를 확인하세요.")
    try:key=serialization.load_pem_public_key(value.encode("ascii"))
    except (ValueError,TypeError):raise ValueError("RSA 공개 키를 확인하세요.") from None
    if not isinstance(key,rsa.RSAPublicKey) or key.key_size!=3072 or key.public_numbers().e!=65537:
        raise ValueError("3072비트 RSA 공개 키만 사용할 수 있습니다.")
    return key

def make_private():
    return rsa.generate_private_key(public_exponent=65537,key_size=3072)

def public_pem(private):
    return private.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")

def _b64(value):
    return base64.b64encode(value).decode("ascii")

def seal(key,data,direction,challenge):
    aad=associated(direction,challenge)
    body=json.dumps(data,ensure_ascii=False,separators=(",",":")).encode("utf-8")
    if len(body)>16000:raise ValueError("암호화할 내용이 너무 큽니다.")
    material=AESGCM.generate_key(256)
    nonce=os.urandom(12)
    return {"version":1,"alg":ALGORITHM,"challenge":challenge,
            "encrypted_key":_b64(key.encrypt(material,WRAP)),"nonce":_b64(nonce),
            "ciphertext":_b64(AESGCM(material).encrypt(nonce,body,aad))}

def open_sealed(key,data,direction):
    if not isinstance(data,dict) or set(data)!=FIELDS or type(data["version"]) is not int or data["version"]!=1 or data["alg"]!=ALGORITHM:
        raise ValueError("암호화 형식을 확인하세요.")
    aad=associated(direction,data["challenge"])
    try:
        wrapped=base64.b64decode(data["encrypted_key"],validate=True)
        nonce=base64.b64decode(data["nonce"],validate=True)
        encrypted=base64.b64decode(data["ciphertext"],validate=True)
        if len(wrapped)!=384 or len(nonce)!=12 or not 17<=len(encrypted)<=16016:raise ValueError()
        material=key.decrypt(wrapped,WRAP)
        if len(material)!=32:raise ValueError()
        result=json.loads(AESGCM(material).decrypt(nonce,encrypted,aad))
        if not isinstance(result,dict):raise ValueError()
        return result
    except (InvalidTag,ValueError,TypeError,binascii.Error,RecursionError):
        raise ValueError("암호화된 요청을 확인하세요.") from None
