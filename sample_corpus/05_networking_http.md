---
title: Computer Networking and Web Protocols
tags: [systems, networking]
---

# Computer Networking

## TCP Three-Way Handshake and Congestion Control

TCP establishes a reliable full-duplex byte stream via a three-way handshake (SYN, SYN-ACK, ACK) that synchronizes initial sequence numbers and negotiates window scaling. During transfer, congestion control algorithms such as CUBIC and BBR regulate the congestion window (cwnd) to avoid router bufferbloat and packet loss, starting with slow start and backing off upon packet drops or rising round-trip latency.

## TLS 1.3 Handshake and Zero-RTT

TLS 1.3 cuts handshake latency to a single round-trip (1-RTT) by sending ephemeral Diffie-Hellman key shares in the initial ClientHello message and removing legacy RSA key exchange and weak ciphers. Forward secrecy is mandatory so compromising a server's long-term private key cannot decrypt past traffic. For repeat connections, TLS 1.3 also supports 0-RTT early data, though applications must guard against replay attacks.

## HTTP/2 Multiplexing vs HTTP/3 over QUIC

HTTP/2 multiplexes multiple concurrent request/response streams over a single TCP connection with HPACK header compression, solving application-layer head-of-line blocking. However, because TCP delivers an ordered byte stream, a single lost packet stalls all HTTP/2 streams simultaneously. HTTP/3 runs over QUIC on top of UDP, implementing independent per-stream delivery, built-in TLS 1.3 encryption, and connection migration across Wi-Fi and cellular networks.

## DNS Resolution and TTL Caching

Recursive DNS resolution translates human-readable hostnames to IP addresses by querying the root nameservers, the Top-Level Domain (TLD) nameservers, and finally the authoritative nameserver for the domain. Resolvers cache records according to their Time-To-Live (TTL) value to minimize repeated lookup latency and reduce load on upstream nameservers.
