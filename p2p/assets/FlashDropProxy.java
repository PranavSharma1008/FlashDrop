import java.io.*;
import java.net.*;
import java.util.concurrent.*;

public class FlashDropProxy {
    private static final int BUFFER_SIZE = 262144;
    private static final int SOCKET_BUF = 4194304;
    private static final ExecutorService pool = Executors.newCachedThreadPool();
    private static volatile boolean running = true;
    private static ServerSocket serverSocket = null;
    private static int serverPort = 10808;

    public static void main(String[] args) {
        int port = 10808;
        if (args.length > 0) {
            try {
                port = Integer.parseInt(args[0]);
            } catch (Exception ignored) {}
        }
        serverPort = port;

        try {
            serverSocket = new ServerSocket();
            serverSocket.setReuseAddress(true);
            try {
                serverSocket.setReceiveBufferSize(SOCKET_BUF);
            } catch (Exception ignored) {}
            serverSocket.bind(new InetSocketAddress("0.0.0.0", port), 500);
            System.out.println("FLASHDROP_PROXY_RUNNING:" + port);
            System.out.flush();

            while (running) {
                try {
                    final Socket client = serverSocket.accept();
                    client.setTcpNoDelay(true);
                    try {
                        client.setReceiveBufferSize(SOCKET_BUF);
                        client.setSendBufferSize(SOCKET_BUF);
                    } catch (Exception ignored) {}
                    pool.submit(new Runnable() {
                        public void run() {
                            handleClient(client);
                        }
                    });
                } catch (Exception e) {
                    if (!running) break;
                }
            }
        } catch (Exception e) {
            System.err.println("FLASHDROP_PROXY_ERROR:" + e.getMessage());
            System.exit(1);
        }
    }

    private static void handleClient(Socket client) {
        try {
            client.setSoTimeout(35000);
            InputStream in = client.getInputStream();
            OutputStream out = client.getOutputStream();

            int firstByte = in.read();
            if (firstByte == -1) {
                client.close();
                return;
            }

            if (firstByte == 5) {
                // SOCKS5 protocol
                handleSocks5(client, in, out);
            } else if (firstByte == 4) {
                // SOCKS4 / SOCKS4a protocol
                handleSocks4(client, in, out);
            } else {
                // HTTP / HTTPS CONNECT
                handleHttp(client, in, out, (byte) firstByte);
            }
        } catch (Exception e) {
            try { client.close(); } catch (Exception ignored) {}
        }
    }

    private static void readFully(InputStream in, byte[] b) throws IOException {
        int offset = 0;
        while (offset < b.length) {
            int r = in.read(b, offset, b.length - offset);
            if (r == -1) throw new EOFException("Unexpected EOF");
            offset += r;
        }
    }

    private static void handleSocks5(Socket client, InputStream in, OutputStream out) throws IOException {
        int nmethods = in.read();
        if (nmethods <= 0) { client.close(); return; }
        byte[] methods = new byte[nmethods];
        readFully(in, methods);

        // Send: VER 5, METHOD 0 (NO AUTH REQUIRED)
        out.write(new byte[]{0x05, 0x00});
        out.flush();

        byte[] reqHdr = new byte[4];
        readFully(in, reqHdr);
        int ver = reqHdr[0] & 0xFF;
        int cmd = reqHdr[1] & 0xFF;
        int atyp = reqHdr[3] & 0xFF;

        if (ver != 5 || cmd != 1) { // Only cmd 1 (CONNECT) is supported
            out.write(new byte[]{0x05, 0x07, 0x00, 0x01, 0, 0, 0, 0, 0, 0});
            out.flush();
            client.close();
            return;
        }

        String host;
        if (atyp == 1) { // IPv4
            byte[] ipBytes = new byte[4];
            readFully(in, ipBytes);
            host = InetAddress.getByAddress(ipBytes).getHostAddress();
        } else if (atyp == 3) { // Domain name (resolves over phone cellular DNS)
            int len = in.read();
            if (len <= 0) { client.close(); return; }
            byte[] domainBytes = new byte[len];
            readFully(in, domainBytes);
            host = new String(domainBytes, "UTF-8");
        } else if (atyp == 4) { // IPv6
            byte[] ipBytes = new byte[16];
            readFully(in, ipBytes);
            host = InetAddress.getByAddress(ipBytes).getHostAddress();
        } else {
            client.close();
            return;
        }

        byte[] portBytes = new byte[2];
        readFully(in, portBytes);
        int port = ((portBytes[0] & 0xFF) << 8) | (portBytes[1] & 0xFF);

        Socket target = null;
        try {
            target = new Socket();
            target.setTcpNoDelay(true);
            try {
                target.setReceiveBufferSize(SOCKET_BUF);
                target.setSendBufferSize(SOCKET_BUF);
            } catch (Exception ignored) {}
            target.connect(new InetSocketAddress(host, port), 10000);
        } catch (Exception e) {
            out.write(new byte[]{0x05, 0x04, 0x00, 0x01, 0, 0, 0, 0, 0, 0}); // Host unreachable
            out.flush();
            client.close();
            return;
        }

        // Send SOCKS5 Connection Succeeded
        out.write(new byte[]{0x05, 0x00, 0x00, 0x01, 0, 0, 0, 0, 0, 0});
        out.flush();

        pipeStreams(client, in, out, target);
    }

    private static void handleSocks4(Socket client, InputStream in, OutputStream out) throws IOException {
        int cmd = in.read();
        if (cmd != 1) { client.close(); return; } // Only CONNECT
        byte[] portBytes = new byte[2];
        readFully(in, portBytes);
        int port = ((portBytes[0] & 0xFF) << 8) | (portBytes[1] & 0xFF);
        byte[] ipBytes = new byte[4];
        readFully(in, ipBytes);

        // Read userId until NULL (0)
        int b;
        while ((b = in.read()) != 0 && b != -1) {}

        String host;
        if (ipBytes[0] == 0 && ipBytes[1] == 0 && ipBytes[2] == 0 && ipBytes[3] != 0) {
            // SOCKS4a domain name
            ByteArrayOutputStream hostBuf = new ByteArrayOutputStream();
            while ((b = in.read()) != 0 && b != -1) {
                hostBuf.write(b);
            }
            host = new String(hostBuf.toByteArray(), "UTF-8");
        } else {
            host = InetAddress.getByAddress(ipBytes).getHostAddress();
        }

        Socket target = null;
        try {
            target = new Socket();
            target.setTcpNoDelay(true);
            try {
                target.setReceiveBufferSize(SOCKET_BUF);
                target.setSendBufferSize(SOCKET_BUF);
            } catch (Exception ignored) {}
            target.connect(new InetSocketAddress(host, port), 10000);
        } catch (Exception e) {
            out.write(new byte[]{0x00, 0x5B, 0, 0, 0, 0, 0, 0}); // Request rejected
            out.flush();
            client.close();
            return;
        }

        // 0x00, 0x5A = request granted
        out.write(new byte[]{0x00, 0x5A, 0, 0, 0, 0, 0, 0});
        out.flush();

        pipeStreams(client, in, out, target);
    }

    private static void handleHttp(Socket client, InputStream in, OutputStream out, byte firstByte) throws IOException {
        // Read header up to \r\n\r\n byte-by-byte into ByteArrayOutputStream.
        // Guarantees zero bytes of TLS ClientHello payload past \r\n\r\n are consumed!
        ByteArrayOutputStream headerBuf = new ByteArrayOutputStream();
        headerBuf.write(firstByte);

        int state = (firstByte == '\r') ? 1 : 0;
        int b;
        while ((b = in.read()) != -1) {
            headerBuf.write(b);
            if (b == '\r') {
                if (state == 0 || state == 2) state++;
                else state = 1;
            } else if (b == '\n') {
                if (state == 1 || state == 3) state++;
                else state = 0;
            } else {
                state = 0;
            }
            if (state == 4) break; // Reached \r\n\r\n
            if (headerBuf.size() > 65536) {
                client.close();
                return;
            }
        }

        byte[] headerBytes = headerBuf.toByteArray();
        String headerStr = new String(headerBytes, 0, headerBytes.length, "UTF-8");
        int firstLineEnd = headerStr.indexOf("\r\n");
        if (firstLineEnd == -1) firstLineEnd = headerStr.indexOf("\n");
        if (firstLineEnd == -1) { client.close(); return; }

        String requestLine = headerStr.substring(0, firstLineEnd).trim();

        if (requestLine.startsWith("GET /flashdrop-health")) {
            byte[] body = "OK".getBytes("UTF-8");
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: " + body.length + "\r\nConnection: close\r\n\r\n").getBytes("UTF-8"));
            out.write(body);
            out.flush();
            client.close();
            return;
        }

        if (requestLine.startsWith("GET /proxy.pac")) {
            String pac = "function FindProxyForURL(url, host) {\n"
                       + "  if (isPlainHostName(host) || shExpMatch(host, \"*.local\") || shExpMatch(host, \"127.*\") || shExpMatch(host, \"10.*\") || shExpMatch(host, \"172.16.*\") || shExpMatch(host, \"192.168.*\") || host === \"localhost\") {\n"
                       + "    return \"DIRECT\";\n"
                       + "  }\n"
                       + "  return \"PROXY 127.0.0.1:" + serverPort + "; SOCKS5 127.0.0.1:" + serverPort + "; DIRECT\";\n"
                       + "}\n";
            byte[] body = pac.getBytes("UTF-8");
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: application/x-ns-proxy-autoconfig\r\nContent-Length: " + body.length + "\r\nConnection: close\r\n\r\n").getBytes("UTF-8"));
            out.write(body);
            out.flush();
            client.close();
            return;
        }

        if (requestLine.startsWith("GET /flashdrop-stop")) {
            byte[] body = "STOPPING".getBytes("UTF-8");
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: " + body.length + "\r\nConnection: close\r\n\r\n").getBytes("UTF-8"));
            out.write(body);
            out.flush();
            client.close();
            running = false;
            try { serverSocket.close(); } catch (Exception ignored) {}
            new Thread(new Runnable() {
                public void run() {
                    try { Thread.sleep(200); } catch (Exception ignored) {}
                    System.exit(0);
                }
            }).start();
            return;
        }

        if (requestLine.startsWith("CONNECT ")) {
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) { client.close(); return; }
            String targetHostPort = parts[1];
            String host;
            int port = 443;
            int colonIdx = targetHostPort.lastIndexOf(':');
            if (colonIdx != -1) {
                host = targetHostPort.substring(0, colonIdx);
                try {
                    port = Integer.parseInt(targetHostPort.substring(colonIdx + 1));
                } catch (Exception ignored) {}
            } else {
                host = targetHostPort;
            }

            Socket target = null;
            try {
                target = new Socket();
                target.setTcpNoDelay(true);
                try {
                    target.setReceiveBufferSize(SOCKET_BUF);
                    target.setSendBufferSize(SOCKET_BUF);
                } catch (Exception ignored) {}
                target.connect(new InetSocketAddress(host, port), 10000);
            } catch (Exception e) {
                out.write("HTTP/1.1 502 Bad Gateway\r\n\r\n".getBytes("UTF-8"));
                out.flush();
                client.close();
                return;
            }

            out.write("HTTP/1.1 200 Connection Established\r\n\r\n".getBytes("UTF-8"));
            out.flush();

            pipeStreams(client, in, out, target);
        } else {
            // Standard HTTP forward
            String[] parts = requestLine.split(" ");
            if (parts.length < 3) { client.close(); return; }
            String urlStr = parts[1];
            URL url;
            try {
                url = new URL(urlStr);
            } catch (Exception e) {
                client.close();
                return;
            }

            String host = url.getHost();
            int port = (url.getPort() != -1) ? url.getPort() : 80;
            String path = url.getFile();
            if (path == null || path.isEmpty()) path = "/";

            Socket target = null;
            try {
                target = new Socket();
                target.setTcpNoDelay(true);
                try {
                    target.setReceiveBufferSize(SOCKET_BUF);
                    target.setSendBufferSize(SOCKET_BUF);
                } catch (Exception ignored) {}
                target.connect(new InetSocketAddress(host, port), 10000);
            } catch (Exception e) {
                out.write("HTTP/1.1 502 Bad Gateway\r\n\r\n".getBytes("UTF-8"));
                out.flush();
                client.close();
                return;
            }

            OutputStream targetOut = target.getOutputStream();
            targetOut.write((parts[0] + " " + path + " " + parts[2] + "\r\n").getBytes("UTF-8"));
            String restOfHeaders = headerStr.substring(firstLineEnd);
            targetOut.write(restOfHeaders.getBytes("UTF-8"));
            targetOut.flush();

            pipeStreams(client, in, out, target);
        }
    }

    private static void pipeStreams(final Socket client, final InputStream clientIn, final OutputStream clientOut, final Socket target) throws IOException {
        client.setSoTimeout(0);
        target.setSoTimeout(0);
        final InputStream targetIn = target.getInputStream();
        final OutputStream targetOut = target.getOutputStream();

        pool.submit(new Runnable() {
            public void run() {
                transfer(clientIn, targetOut, client, target);
            }
        });
        pool.submit(new Runnable() {
            public void run() {
                transfer(targetIn, clientOut, target, client);
            }
        });
    }

    private static void transfer(InputStream in, OutputStream out, Socket sIn, Socket sOut) {
        byte[] buf = new byte[BUFFER_SIZE];
        try {
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
            }
            out.flush();
        } catch (Exception ignored) {
        } finally {
            try {
                if (!sOut.isOutputShutdown()) {
                    sOut.shutdownOutput();
                }
            } catch (Exception ignored) {}
            try {
                if ((sIn.isInputShutdown() && sOut.isOutputShutdown()) || sIn.isClosed() || sOut.isClosed()) {
                    sIn.close();
                    sOut.close();
                }
            } catch (Exception ignored) {}
        }
    }
}
