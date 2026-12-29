package com.easypilot.link;

import java.io.ByteArrayOutputStream;
import java.math.BigInteger;
import java.nio.charset.Charset;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import javax.crypto.Cipher;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * SSH 私钥解析：把用户选的密钥文件变成 JSch 能吃的 PEM。
 *
 * 支持两种输入：
 *   1. OpenSSH / PEM 私钥 —— 原样交给 JSch（JSch 自己认）。
 *   2. PuTTY PPK v2（ssh-rsa）—— JSch 不认，这里手工解析并转成 PKCS#1 PEM。
 *
 * PPK v3（含 ed25519）暂不支持：它用 Argon2 派生密钥，为它拉一个 BouncyCastle
 * 进来不值得。这类密钥让用户用 PuTTYgen 另存为 OpenSSH 格式即可。
 */
public final class SshKey {

  private static final Charset ASCII = Charset.forName("US-ASCII");

  /** 转换结果：pem 要么是给 JSch 的字节，要么是给用户看的错误。 */
  public static final class Result {
    public final byte[] pem;
    public final String error;
    public final String kind;

    private Result(byte[] pem, String error, String kind) {
      this.pem = pem;
      this.error = error;
      this.kind = kind;
    }

    static Result ok(byte[] pem, String kind) {
      return new Result(pem, null, kind);
    }

    static Result fail(String error, String kind) {
      return new Result(null, error, kind);
    }

    public boolean isOk() {
      return pem != null;
    }
  }

  private SshKey() {
  }

  public static Result parse(byte[] raw, String passphrase) {
    if (raw == null || raw.length == 0) {
      return Result.fail("密钥文件是空的", "unknown");
    }
    String text = new String(raw, Charset.forName("UTF-8"));

    if (text.contains("-----BEGIN")) {
      // OpenSSH 新格式（BEGIN OPENSSH PRIVATE KEY）与老 PEM JSch 都能认
      return Result.ok(raw, text.contains("BEGIN OPENSSH") ? "OpenSSH" : "PEM");
    }
    if (text.contains("PuTTY-User-Key-File")) {
      return parsePpk(text, passphrase);
    }
    return Result.fail("认不出的密钥格式（既不是 PEM 也不是 PPK）", "unknown");
  }

  // ---------------------------------------------------------------- PPK v2

  private static Result parsePpk(String text, String passphrase) {
    Map<String, String> header = new LinkedHashMap<String, String>();
    List<String> lines = new ArrayList<String>();
    for (String line : text.split("\r?\n")) {
      lines.add(line);
    }

    int i = 0;
    // 头部若干 "Key: Value"
    while (i < lines.size()) {
      String line = lines.get(i).trim();
      if (line.startsWith("PuTTY-User-Key-File-3")) {
        return Result.fail("这是 PPK v3，Argon2 加密暂不支持。请用 PuTTYgen 另存为 "
            + "OpenSSH 格式（Conversions → Export OpenSSH key）", "PPK v3");
      }
      int colon = line.indexOf(':');
      if (colon <= 0) {
        break;
      }
      header.put(line.substring(0, colon).trim(), line.substring(colon + 1).trim());
      i++;
    }

    String type = header.get("PuTTY-User-Key-File-2");
    if (type == null) {
      return Result.fail("不是 PPK v2 文件（缺 PuTTY-User-Key-File-2 头）", "PPK");
    }
    if (!"ssh-rsa".equals(type)) {
      return Result.fail("只支持 ssh-rsa 类型的 PPK，当前是 " + type, "PPK");
    }

    byte[] publicBlob = readBlock(lines, header, "Public-Lines", i);
    if (publicBlob == null) {
      return Result.fail("PPK 的 Public-Lines 读不出来", "PPK");
    }
    byte[] privateBlob = readBlock(lines, header, "Private-Lines", i);
    if (privateBlob == null) {
      return Result.fail("PPK 的 Private-Lines 读不出来", "PPK");
    }

    String enc = header.get("Encryption");
    boolean encrypted = enc != null && !"none".equalsIgnoreCase(enc);
    if (encrypted) {
      if (passphrase == null || passphrase.isEmpty()) {
        return Result.fail("这是带密码的 PPK，请输入密钥密码", "PPK");
      }
      if (!"aes256-cbc".equalsIgnoreCase(enc)) {
        return Result.fail("PPK 加密方式 " + enc + " 暂不支持（只支持 aes256-cbc）", "PPK");
      }
      try {
        privateBlob = aesDecrypt(privateBlob, passphrase);
      } catch (Exception e) {
        return Result.fail("PPK 解密失败，密码可能不对", "PPK");
      }
    }

    try {
      byte[] pem = ppkToPkcs1Pem(publicBlob, privateBlob);
      return Result.ok(pem, "PPK v2");
    } catch (Exception e) {
      return Result.fail("PPK 转 PEM 失败：" + e.getClass().getSimpleName()
          + (e.getMessage() == null ? "" : " " + e.getMessage()), "PPK");
    }
  }

  /** 找到 "Xxx-Lines: N" 后面的 N 行 base64 拼起来。 */
  private static byte[] readBlock(List<String> lines, Map<String, String> header,
                                  String key, int from) {
    String countStr = header.get(key);
    if (countStr == null) {
      return null;
    }
    int count;
    try {
      count = Integer.parseInt(countStr.trim());
    } catch (NumberFormatException e) {
      return null;
    }
    // 从 from 开始找到 "key:" 那一行，再读后面 count 行
    int idx = -1;
    for (int j = from; j < lines.size(); j++) {
      if (lines.get(j).trim().startsWith(key + ":")) {
        idx = j + 1;
        break;
      }
    }
    if (idx < 0 || idx + count > lines.size()) {
      return null;
    }
    StringBuilder sb = new StringBuilder();
    for (int j = idx; j < idx + count; j++) {
      sb.append(lines.get(j).trim());
    }
    return Base64Compat.decode(sb.toString());
  }

  /**
   * PuTTY 的密钥派生：SHA1(4 个零字节 + 密码)，取 32 字节（SHA1 只给 20 字节，
   * 后面按 PuTTY 的做法继续哈希补齐）。IV 全零，PKCS#7 去填充。
   */
  private static byte[] aesDecrypt(byte[] data, String passphrase) throws Exception {
    byte[] seed = new byte[4 + passphrase.getBytes(Charset.forName("UTF-8")).length];
    System.arraycopy(passphrase.getBytes(Charset.forName("UTF-8")), 0, seed, 4,
        seed.length - 4);

    MessageDigest sha1 = MessageDigest.getInstance("SHA-1");
    byte[] prev = sha1.digest(seed);
    byte[] key = new byte[32];
    int off = 0;
    byte[] block = prev;
    while (off < key.length) {
      int n = Math.min(block.length, key.length - off);
      System.arraycopy(block, 0, key, off, n);
      off += n;
      MessageDigest d = MessageDigest.getInstance("SHA-1");
      d.update(prev);
      d.update(seed);
      prev = d.digest();
      block = prev;
    }

    Cipher cipher = Cipher.getInstance("AES/CBC/NoPadding");
    cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
        new IvParameterSpec(new byte[16]));
    byte[] plain = cipher.doFinal(data);
    int pad = plain[plain.length - 1] & 0xFF;
    if (pad <= 0 || pad > 16 || pad > plain.length) {
      throw new IllegalStateException("padding 异常");
    }
    byte[] out = new byte[plain.length - pad];
    System.arraycopy(plain, 0, out, 0, out.length);
    return out;
  }

  /**
   * PPK 的两个 blob 都是 SSH wire 格式，转成 PKCS#1 RSAPrivateKey 的 DER。
   *
   * public  blob: string "ssh-rsa", mpint e, mpint n
   * private blob: mpint d, mpint p, mpint q, mpint iqmp
   */
  private static byte[] ppkToPkcs1Pem(byte[] publicBlob, byte[] privateBlob)
      throws Exception {
    SshReader pub = new SshReader(publicBlob);
    String type = pub.readStringUtf8();
    if (!"ssh-rsa".equals(type)) {
      throw new IllegalStateException("公钥类型不是 ssh-rsa: " + type);
    }
    BigInteger e = pub.readMpint();
    BigInteger n = pub.readMpint();

    SshReader prv = new SshReader(privateBlob);
    BigInteger d = prv.readMpint();
    BigInteger p = prv.readMpint();
    BigInteger q = prv.readMpint();
    BigInteger iqmp = prv.readMpint();

    BigInteger one = BigInteger.ONE;
    BigInteger dmp1 = d.mod(p.subtract(one));
    BigInteger dmq1 = d.mod(q.subtract(one));

    ByteArrayOutputStream body = new ByteArrayOutputStream();
    body.write(Der.integer(BigInteger.ZERO));
    body.write(Der.integer(n));
    body.write(Der.integer(e));
    body.write(Der.integer(d));
    body.write(Der.integer(p));
    body.write(Der.integer(q));
    body.write(Der.integer(dmp1));
    body.write(Der.integer(dmq1));
    body.write(Der.integer(iqmp));
    byte[] der = Der.sequence(body.toByteArray());

    String b64 = Base64Compat.encode(der);
    StringBuilder pem = new StringBuilder("-----BEGIN RSA PRIVATE KEY-----\n");
    for (int i = 0; i < b64.length(); i += 64) {
      pem.append(b64, i, Math.min(i + 64, b64.length())).append('\n');
    }
    pem.append("-----END RSA PRIVATE KEY-----\n");
    return pem.toString().getBytes(ASCII);
  }

  // ---------------------------------------------------------------- helpers

  /** SSH wire 格式读入器（mpint / string）。 */
  private static final class SshReader {
    private final byte[] buf;
    private int pos;

    SshReader(byte[] buf) {
      this.buf = buf;
    }

    String readStringUtf8() {
      int len = readU32();
      String s = new String(buf, pos, len, Charset.forName("UTF-8"));
      pos += len;
      return s;
    }

    BigInteger readMpint() {
      int len = readU32();
      byte[] v = new byte[len];
      System.arraycopy(buf, pos, v, 0, len);
      pos += len;
      return v.length == 0 ? BigInteger.ZERO : new BigInteger(v);
    }

    private int readU32() {
      return ((buf[pos++] & 0xFF) << 24) | ((buf[pos++] & 0xFF) << 16)
          | ((buf[pos++] & 0xFF) << 8) | (buf[pos++] & 0xFF);
    }
  }

  /** 最小 DER 编码（只够编 INTEGER 和 SEQUENCE）。 */
  private static final class Der {
    static byte[] length(int len) {
      if (len < 0x80) {
        return new byte[]{(byte) len};
      }
      if (len < 0x100) {
        return new byte[]{(byte) 0x81, (byte) len};
      }
      if (len < 0x10000) {
        return new byte[]{(byte) 0x82, (byte) (len >> 8), (byte) len};
      }
      return new byte[]{(byte) 0x83, (byte) (len >> 16), (byte) (len >> 8), (byte) len};
    }

    static byte[] integer(BigInteger v) {
      byte[] raw = v.toByteArray();       // 已带符号位处理
      ByteArrayOutputStream out = new ByteArrayOutputStream();
      out.write(0x02);
      byte[] l = length(raw.length);
      out.write(l, 0, l.length);
      out.write(raw, 0, raw.length);
      return out.toByteArray();
    }

    static byte[] sequence(byte[] content) {
      ByteArrayOutputStream out = new ByteArrayOutputStream();
      out.write(0x30);
      byte[] l = length(content.length);
      out.write(l, 0, l.length);
      out.write(content, 0, content.length);
      return out.toByteArray();
    }
  }

  /** android.util.Base64 在纯 Java 单元测试里不好用，这里自带一份。 */
  static final class Base64Compat {
    private static final char[] MAP =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".toCharArray();

    static String encode(byte[] data) {
      StringBuilder sb = new StringBuilder((data.length + 2) / 3 * 4);
      for (int i = 0; i < data.length; i += 3) {
        int b0 = data[i] & 0xFF;
        int b1 = i + 1 < data.length ? data[i + 1] & 0xFF : 0;
        int b2 = i + 2 < data.length ? data[i + 2] & 0xFF : 0;
        sb.append(MAP[b0 >> 2]);
        sb.append(MAP[((b0 & 0x03) << 4) | (b1 >> 4)]);
        sb.append(i + 1 < data.length ? MAP[((b1 & 0x0F) << 2) | (b2 >> 6)] : '=');
        sb.append(i + 2 < data.length ? MAP[b2 & 0x3F] : '=');
      }
      return sb.toString();
    }

    static byte[] decode(String s) {
      StringBuilder clean = new StringBuilder(s.length());
      for (int i = 0; i < s.length(); i++) {
        char c = s.charAt(i);
        if (c != '=' && c != '\n' && c != '\r' && c != ' ' && c != '\t') {
          clean.append(c);
        }
      }
      int len = clean.length();
      ByteArrayOutputStream out = new ByteArrayOutputStream(len * 3 / 4 + 3);
      for (int i = 0; i < len; i += 4) {
        int c0 = index(clean.charAt(i));
        int c1 = i + 1 < len ? index(clean.charAt(i + 1)) : 0;
        int c2 = i + 2 < len ? index(clean.charAt(i + 2)) : 0;
        int c3 = i + 3 < len ? index(clean.charAt(i + 3)) : 0;
        int v = (c0 << 18) | (c1 << 12) | (c2 << 6) | c3;
        out.write((v >> 16) & 0xFF);
        if (i + 2 < len) {
          out.write((v >> 8) & 0xFF);
        }
        if (i + 3 < len) {
          out.write(v & 0xFF);
        }
      }
      return out.toByteArray();
    }

    private static int index(char c) {
      if (c >= 'A' && c <= 'Z') {
        return c - 'A';
      }
      if (c >= 'a' && c <= 'z') {
        return c - 'a' + 26;
      }
      if (c >= '0' && c <= '9') {
        return c - '0' + 52;
      }
      return c == '+' ? 62 : 63;
    }
  }
}
