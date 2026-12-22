// Check the Linux AF_VSOCK paths from inside an unprivileged Kata container.
package main

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"net"
	"os"

	"golang.org/x/sys/unix"
)

const (
	hostPort  = 18080
	guestPort = 18081
	unbound   = 18082
)

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: vsock-guest PROBE_ID")
		os.Exit(2)
	}
	if err := probe(os.Args[1]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func probe(probeID string) error {
	if os.Geteuid() != 65534 {
		return fmt.Errorf("expected guest UID 65534, got %d", os.Geteuid())
	}
	interfaces, err := net.Interfaces()
	if err != nil {
		return fmt.Errorf("list interfaces: %w", err)
	}
	for _, device := range interfaces {
		if device.Flags&net.FlagLoopback == 0 {
			return fmt.Errorf("unexpected guest network interface %s", device.Name)
		}
	}
	fmt.Println("guest has no non-loopback network interfaces")
	listener, err := socket()
	if err != nil {
		return err
	}
	defer unix.Close(listener)
	if err := unix.Bind(listener, &unix.SockaddrVM{CID: unix.VMADDR_CID_ANY, Port: guestPort}); err != nil {
		return fmt.Errorf("bind guest port: %w", err)
	}
	if err := unix.Listen(listener, 1); err != nil {
		return err
	}

	if err := probeUnbound(); err != nil {
		return err
	}
	if err := echoFromHost(probeID); err != nil {
		return err
	}
	fd, peer, err := unix.Accept4(listener, unix.SOCK_CLOEXEC)
	if err != nil {
		return fmt.Errorf("accept host connection: %w", err)
	}
	stream := os.NewFile(uintptr(fd), "host-to-guest")
	defer stream.Close()
	if err := setTimeout(fd); err != nil {
		return err
	}
	address, ok := peer.(*unix.SockaddrVM)
	if !ok || address.CID != unix.VMADDR_CID_HOST {
		return fmt.Errorf("unexpected host address: %v", peer)
	}
	input, err := readPayload(stream)
	if err != nil {
		return fmt.Errorf("read host request: %w", err)
	}
	if !bytes.Equal(input, append([]byte{255, 0}, []byte("mac-to-kata:"+probeID+"\n")...)) {
		return fmt.Errorf("unexpected host request: %x", input)
	}
	if err := writeAndFinish(stream, input); err != nil {
		return fmt.Errorf("send guest echo: %w", err)
	}
	fmt.Printf("guest UID %d accepted host CID %d at port %d\n", os.Geteuid(), address.CID, guestPort)
	return nil
}

func probeUnbound() error {
	fd, err := socket()
	if err != nil {
		return err
	}
	defer unix.Close(fd)
	err = unix.Connect(fd, &unix.SockaddrVM{CID: unix.VMADDR_CID_HOST, Port: unbound})
	if !errors.Is(err, unix.ECONNRESET) && !errors.Is(err, unix.ECONNREFUSED) {
		return fmt.Errorf("unregistered host port %d: expected rejection, got %v", unbound, err)
	}
	fmt.Printf("unregistered host port %d: %v\n", unbound, err)
	return nil
}

func echoFromHost(probeID string) error {
	fd, err := socket()
	if err != nil {
		return err
	}
	stream := os.NewFile(uintptr(fd), "guest-to-host")
	defer stream.Close()
	if err := unix.Connect(fd, &unix.SockaddrVM{CID: unix.VMADDR_CID_HOST, Port: hostPort}); err != nil {
		return fmt.Errorf("connect host listener: %w", err)
	}
	payload := append([]byte{0, 255}, []byte("kata-to-mac:"+probeID+"\n")...)
	if err := writeAndFinish(stream, payload); err != nil {
		return fmt.Errorf("send guest request: %w", err)
	}
	reply, err := readPayload(stream)
	if err != nil {
		return fmt.Errorf("read host echo: %w", err)
	}
	if !bytes.Equal(payload, reply) {
		return fmt.Errorf("unexpected host echo: %x", reply)
	}
	return nil
}

func socket() (int, error) {
	fd, err := unix.Socket(unix.AF_VSOCK, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	if err := setTimeout(fd); err != nil {
		unix.Close(fd)
		return -1, err
	}
	return fd, nil
}

func setTimeout(fd int) error {
	timeout := unix.Timeval{Sec: 4}
	if err := unix.SetsockoptTimeval(fd, unix.SOL_SOCKET, unix.SO_RCVTIMEO, &timeout); err != nil {
		return err
	}
	return unix.SetsockoptTimeval(fd, unix.SOL_SOCKET, unix.SO_SNDTIMEO, &timeout)
}

func readPayload(stream *os.File) ([]byte, error) {
	data, err := io.ReadAll(io.LimitReader(stream, 1025))
	if len(data) > 1024 {
		return nil, fmt.Errorf("oversized payload")
	}
	return data, err
}

func writeAndFinish(stream *os.File, data []byte) error {
	if _, err := stream.Write(data); err != nil {
		return err
	}
	return unix.Shutdown(int(stream.Fd()), unix.SHUT_WR)
}
