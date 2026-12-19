import pytest
import socket
from pexpect import TIMEOUT, EOF
import subprocess

from labgrid import Environment
from labgrid.driver import SSHDriver, ExecutionError
from labgrid.exceptions import NoResourceFoundError
from labgrid.resource import NetworkService
from labgrid.util.helper import get_free_port

@pytest.fixture(scope='function')
def ssh_driver_mocked(target, mocker):
    NetworkService(target, "service", "1.2.3.4", "root")
    call = mocker.patch('subprocess.call')
    call.return_value = 0
    popen = mocker.patch('subprocess.Popen', autospec=True)
    path = mocker.patch('os.path.exists')
    path.return_value = True
    instance_mock = mocker.MagicMock()
    popen.return_value = instance_mock
    instance_mock.wait = mocker.MagicMock(return_value=0)
    instance_mock.communicate = mocker.MagicMock(return_value=(b"", b""))
    return SSHDriver(target, "ssh")

def test_create_fail_missing_resource(target):
    with pytest.raises(NoResourceFoundError):
        SSHDriver(target, "ssh")

def test_create(ssh_driver_mocked):
    assert isinstance(ssh_driver_mocked, SSHDriver)

def test_extra_options_str(target, ssh_driver_mocked):
    s = ssh_driver_mocked
    s.extra_options = "-o HostKeyAlgorithms=+ssh-rsa"
    target.activate(s)
    assert "HostKeyAlgorithms=+ssh-rsa" in s.ssh_prefix

def test_extra_options_list(target, ssh_driver_mocked):
    ssh_driver_mocked.extra_options = [
        "-o", "HostKeyAlgorithms=+ssh-rsa",
        "-o", "HostKeyAlgorithms=+ssh-dsa",
    ]
    target.activate(ssh_driver_mocked)
    assert "HostKeyAlgorithms=+ssh-rsa" in ssh_driver_mocked.ssh_prefix
    assert "HostKeyAlgorithms=+ssh-dsa" in ssh_driver_mocked.ssh_prefix

def test_extra_options_empty(target, ssh_driver_mocked):
    target.activate(ssh_driver_mocked)
    assert "" not in ssh_driver_mocked.ssh_prefix

def test_run_check(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    s._run = mocker.MagicMock(return_value=(['success'], [], 0))
    res = s.run_check("test")
    assert res == ['success']
    res = s.run("test")
    assert res == (['success'], [], 0)
    target.deactivate(s)

def test_run_check_raise(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    s._run = mocker.MagicMock(return_value=(['error'], [], 1))
    with pytest.raises(ExecutionError):
        res = s.run_check("test")
    res = s.run("test")
    assert res == (['error'], [], 1)
    target.deactivate(s)

def test_is_alive_false_if_not_activated(ssh_driver_mocked):
    assert ssh_driver_mocked.is_alive() is False

def test_is_alive_follows_keepalive(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    subprocess.Popen.reset_mock()
    subprocess.call.reset_mock()

    s._keepalive.poll.return_value = None
    assert s.is_alive() is True

    s._keepalive.poll.return_value = 255
    assert s.is_alive() is False

    # only checking the local process, no connection to the target
    assert subprocess.Popen.call_count == 0
    assert subprocess.call.call_count == 0
    target.deactivate(s)

def _commands(mock, marker):
    return [c.args[0] for c in mock.call_args_list if marker in c.args[0]]

def test_run_reconnects_if_keepalive_died(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    on_activate = mocker.spy(s, "on_activate")
    on_deactivate = mocker.spy(s, "on_deactivate")

    s._keepalive.poll.return_value = 255
    subprocess.Popen.reset_mock()
    s.run("echo-marker")

    assert on_deactivate.call_count == 1
    assert on_activate.call_count == 1
    # a new connection was set up before the command was sent, and the command ran only once
    assert len(_commands(subprocess.Popen, "echo-marker")) == 1
    calls = [c.args[0] for c in subprocess.Popen.call_args_list]
    assert "-MN" in calls[0]
    assert calls[-1][-1] == "echo-marker"
    target.deactivate(s)

def test_run_does_not_reconnect_if_keepalive_running(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    on_activate = mocker.spy(s, "on_activate")
    on_deactivate = mocker.spy(s, "on_deactivate")

    s._keepalive.poll.return_value = None
    s.run("echo-marker")

    assert on_activate.call_count == 0
    assert on_deactivate.call_count == 0
    target.deactivate(s)

def test_reconnect_logs_cleanup_error_and_reactivates(target, ssh_driver_mocked, mocker, caplog):
    s = ssh_driver_mocked
    target.activate(s)
    on_activate = mocker.spy(s, "on_activate")
    mocker.patch.object(s, "on_deactivate", side_effect=RuntimeError("master did not exit"))

    s._keepalive.poll.return_value = 255
    s.run("echo-marker")

    assert on_activate.call_count == 1
    assert "Failed to clean up the dead connection" in caplog.text
    assert len(_commands(subprocess.Popen, "echo-marker")) == 1

def test_failed_reconnect_does_not_run_command_and_is_retried(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    on_activate = mocker.patch.object(
        s, "on_activate", side_effect=[Exception("Timeout while waiting for ssh connection"), None]
    )

    s._keepalive.poll.return_value = 255
    with pytest.raises(Exception, match="Timeout while waiting"):
        s.run("echo-marker")
    assert _commands(subprocess.Popen, "echo-marker") == []
    assert not s.is_alive()

    # the next call tries again, even though the failed attempt left no keepalive behind
    s.run("echo-marker")
    assert on_activate.call_count == 2
    assert len(_commands(subprocess.Popen, "echo-marker")) == 1
    target.deactivate(s)

@pytest.mark.parametrize("method,args", [
    ("put", ("local", "/remote")),
    ("get", ("/remote", "local")),
    ("scp", {"src": "local", "dst": ":/remote"}),
])
def test_file_transfer_reconnects_if_keepalive_died(target, ssh_driver_mocked, mocker, method, args):
    s = ssh_driver_mocked
    target.activate(s)
    on_activate = mocker.spy(s, "on_activate")
    s._keepalive.poll.return_value = 255

    if isinstance(args, dict):
        getattr(s, method)(**args)
    else:
        getattr(s, method)(*args)

    assert on_activate.call_count == 1
    target.deactivate(s)

def test_default_tools(target):
    NetworkService(target, "service", "1.2.3.4", "root")
    s = SSHDriver(target, "ssh")
    assert [s._ssh, s._scp, s._sshfs, s._rsync] == ["ssh", "scp", "sshfs", "rsync"]

def test_custom_tools(target, tmpdir):
    p = tmpdir.join("config.yaml")
    p.write(
        """
        tools:
          ssh: "/path/to/ssh"
          scp: "/path/to/scp"
          sshfs: "/path/to/sshfs"
          rsync: "/path/to/rsync"
        """
    )
    target.env = Environment(str(p))
    NetworkService(target, "service", "1.2.3.4", "root")
    s = SSHDriver(target, "ssh")
    assert [s._ssh, s._scp, s._sshfs, s._rsync] == [f"/path/to/{t}" for t in ("ssh", "scp", "sshfs", "rsync")]

def test_run_no_username(target, mocker):
    NetworkService(target, "service", "1.2.3.4")
    mocker.patch('os.path.exists', return_value=True)
    mocker.patch('subprocess.call', return_value=0)
    popen = mocker.patch('subprocess.Popen', autospec=True)
    master = mocker.MagicMock()
    master.wait = mocker.MagicMock(return_value=0)
    master.communicate = mocker.MagicMock(return_value=(b"", b""))
    keepalive = mocker.MagicMock()
    keepalive.poll = mocker.MagicMock(return_value=None)
    keepalive.communicate = mocker.MagicMock(return_value=("", ""))
    run = mocker.MagicMock()
    run.communicate = mocker.MagicMock(return_value=(b"Hello\n", b""))
    run.returncode = 0
    popen.side_effect = [
        master,
        keepalive,
        run,
    ]

    SSHDriver(target, "ssh")
    s = target.get_driver("SSHDriver")

    assert s.networkservice.username is None
    assert s.run("echo Hello") == (["Hello"], [], 0)
    for call in popen.call_args_list:
        assert "-l" not in call.args[0]

    target.deactivate(s)

def test_put_get_no_username(target, mocker):
    NetworkService(target, "service", "1.2.3.4")
    popen = mocker.patch('subprocess.Popen', autospec=True)
    mocker.patch('os.path.exists', return_value=True)
    call = mocker.patch('subprocess.call', return_value=0)
    master = mocker.MagicMock()
    master.wait = mocker.MagicMock(return_value=0)
    master.communicate = mocker.MagicMock(return_value=(b"", b""))
    keepalive = mocker.MagicMock()
    keepalive.poll = mocker.MagicMock(return_value=None)
    keepalive.communicate = mocker.MagicMock(return_value=("", ""))
    popen.side_effect = [master, keepalive]

    SSHDriver(target, "ssh")
    s = target.get_driver("SSHDriver")

    s.put("/tmp/local-file", "/tmp/remote-file")
    s.get("/tmp/remote-file", "/tmp/local-file")

    assert call.call_args_list[0].args[0][-1] == "1.2.3.4:/tmp/remote-file"
    assert "@" not in call.call_args_list[0].args[0][-1]
    assert call.call_args_list[1].args[0][-2] == "1.2.3.4:/tmp/remote-file"
    assert "@" not in call.call_args_list[1].args[0][-2]

    target.deactivate(s)

def test_networkservice_export_keeps_empty_username_for_compat():
    from labgrid.remote.exporter import NetworkServiceExport

    export = NetworkServiceExport(
        {
            "avail": True,
            "cls": "NetworkService",
            "params": {
                "address": "1.2.3.4",
                "port": 22,
            },
        },
        host="testhost",
        proxy="testproxy",
        proxy_required=False,
    )

    assert export.local.username is None
    assert export._get_params()["username"] == ""

@pytest.fixture(scope='function')
def ssh_localhost(target, pytestconfig):
    name = pytestconfig.getoption("--ssh-username")
    NetworkService(target, "service", "localhost", name)
    SSHDriver(target, "ssh")
    s = target.get_driver("SSHDriver")
    return s

@pytest.mark.sshusername
def test_local_put(ssh_localhost, tmpdir):
    p = tmpdir.join("config.yaml")
    p.write(
        """PUT Teststring"""
    )

    ssh_localhost.put(str(p), "/tmp/test_put_yaml")
    assert open('/tmp/test_put_yaml', 'r').readlines() == [ "PUT Teststring" ]

@pytest.mark.sshusername
def test_local_no_final_line_remove(ssh_localhost, tmpdir):
    p = tmpdir.join("test_no_line_remove")
    p.write("teststring")

    ssh_localhost.put(str(p), "/tmp/test_line_remove")
    stdout, stderr, _ = ssh_localhost.run("cat /tmp/test_line_remove")
    assert stdout == [ "teststring" ]

@pytest.mark.sshusername
def test_local_final_line_remove_empty(ssh_localhost, tmpdir):
    p = tmpdir.join("test_no_line_remove")
    p.write("teststring\n")

    ssh_localhost.put(str(p), "/tmp/test_line_remove")
    stdout, stderr, _ = ssh_localhost.run("cat /tmp/test_line_remove")
    assert stdout == [ "teststring" ]

@pytest.mark.sshusername
def test_local_put_dir(ssh_localhost, tmpdir):
    d = tmpdir.mkdir("test_put_dir");
    p = d.join("config.yaml")
    p.write(
        """PUT Teststring"""
    )

    ssh_localhost.put(str(d), "/tmp/test_put_dir")
    assert open('/tmp/test_put_dir/config.yaml', 'r').readlines() == [ "PUT Teststring" ]

@pytest.mark.sshusername
def test_local_get(ssh_localhost, tmpdir):
    p = tmpdir.join("config.yaml")
    p.write(
        """GET Teststring"""
    )

    ssh_localhost.get(str(p), "/tmp/test_get_yaml")
    assert open('/tmp/test_get_yaml', 'r').readlines() == [ "GET Teststring" ]

@pytest.mark.sshusername
def test_local_get_dir(ssh_localhost, tmpdir):
    d = tmpdir.mkdir("test_get_dir");
    p = d.join("config.yaml")
    p.write(
        """GET Teststring"""
    )

    ssh_localhost.get(str(d), "/tmp/test_get_dir")
    assert open('/tmp/test_get_dir/config.yaml', 'r').readlines() == [ "GET Teststring" ]

@pytest.mark.sshusername
def test_local_run(ssh_localhost, tmpdir):

    res = ssh_localhost.run("echo Hello")
    assert res == (["Hello"], [], 0)

@pytest.mark.sshusername
def test_local_run_check(ssh_localhost, tmpdir):

    res = ssh_localhost.run_check("echo Hello")
    assert res == (["Hello"])

@pytest.mark.sshusername
def test_local_port_forward(ssh_localhost, tmpdir):
    remoteport = get_free_port()
    test_string = "Hello World"

    with ssh_localhost.local_forward(remoteport) as localport:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as send_socket:
                server_socket.bind(("127.0.0.1", remoteport))
                server_socket.listen(1)

                send_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                send_socket.connect(("127.0.0.1", localport))

                client_socket, address = server_socket.accept()
                send_socket.send(test_string.encode('utf-8'))

                assert client_socket.recv(16).decode("utf-8") == test_string

def test_deprecated_local_port_forward(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    s.local_forward = mocker.MagicMock()
    s.local_forward.return_value.__enter__.return_value = 42000

    with pytest.warns(DeprecationWarning, match="use local_forward"):
        with s.forward_local_port(remoteport=1234, localport=None) as local_port:
            assert local_port == 42000
    s.local_forward.assert_called_once_with(1234, local_port=0)

@pytest.mark.sshusername
def test_remote_port_forward(ssh_localhost, tmpdir):
    remoteport = get_free_port()
    localport = get_free_port()
    test_string = "Hello World"

    with ssh_localhost.remote_forward(localport, remote_port=remoteport):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as send_socket:
                server_socket.bind(("127.0.0.1", localport))
                server_socket.listen(1)

                send_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                send_socket.connect(("127.0.0.1", remoteport))

                client_socket, address = server_socket.accept()
                send_socket.send(test_string.encode('utf-8'))

                assert client_socket.recv(16).decode("utf-8") == test_string

@pytest.mark.sshusername
def test_remote_port_forward_auto_allocation(ssh_localhost, tmpdir):
    localport = get_free_port()
    test_string = "Hello World"

    with ssh_localhost.remote_forward(localport) as remoteport:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as send_socket:
                server_socket.bind(("127.0.0.1", localport))
                server_socket.listen(1)

                send_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                send_socket.connect(("127.0.0.1", remoteport))

                client_socket, address = server_socket.accept()
                send_socket.send(test_string.encode('utf-8'))

                assert client_socket.recv(16).decode("utf-8") == test_string

def test_deprecated_remote_port_forward(target, ssh_driver_mocked, mocker):
    s = ssh_driver_mocked
    target.activate(s)
    s.remote_forward = mocker.MagicMock()

    with pytest.warns(DeprecationWarning, match="use remote_forward"):
        with s.forward_remote_port(remoteport=42000, localport=1234) as result:
            assert result is None
    s.remote_forward.assert_called_once_with(1234, remote_port=42000)


@pytest.mark.sshusername
def test_unix_socket_forward(ssh_localhost, tmpdir):
    p = tmpdir.join("console.sock")
    test_string = "Hello World"

    with ssh_localhost.forward_unix_socket(str(p)) as localport:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server_socket:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as send_socket:
                server_socket.bind(str(p))
                server_socket.listen(1)

                send_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                send_socket.connect(("127.0.0.1", localport))

                client_socket, address = server_socket.accept()
                send_socket.send(test_string.encode("utf-8"))

                assert client_socket.recv(16).decode("utf-8") == test_string

@pytest.mark.sshusername
def test_start_process_simple(ssh_localhost):
    with ssh_localhost.start_process("echo Hello World") as p:
        assert p.read_nonblocking(6, timeout=10.0) == b"Hello "
        assert p.read_nonblocking(7, timeout=10.0) == b"World\n"
        with pytest.raises(EOF):
            p.read_nonblocking(1, timeout=1)

    with ssh_localhost.start_process("echo Hello World") as p:
        p.expect("Hello World")
        p.expect(EOF)
        with pytest.raises(EOF):
            p.expect(r".")


@pytest.mark.sshusername
def test_start_process_timeout(ssh_localhost):
    with ssh_localhost.start_process("cat") as p:
        with pytest.raises(TIMEOUT):
            p.read_nonblocking(100, timeout=5)

        with pytest.raises(TIMEOUT):
            p.expect("Never found", timeout=5)

@pytest.mark.sshusername
def test_start_process_stream(ssh_localhost):
    with ssh_localhost.start_process("cat") as p:
        p.write(b"Hello World\n")
        data = p.read_nonblocking(20, timeout=10.0)
        data = data.decode("utf-8").splitlines()
        # Only one hello world expected. Input echo is disabled
        assert data == ["Hello World"]

        assert p.poll() is None
        assert p.exitcode is None
        p.sendcontrol('d')
        p.expect(EOF)

        assert p.poll() == 0
        assert p.wait() == 0
        assert p.exitcode == 0

    with ssh_localhost.start_process("cat") as p:
        p.write(b"ABCDEF\n")

        p.expect(b"ABCDEF", timeout=10.0)

        assert p.poll() is None
        assert p.exitcode is None
        p.stop()

        code = p.poll()
        assert code is not None
        assert code != 0
        assert p.wait() == code
        assert p.exitcode == code


@pytest.mark.sshusername
def test_start_process_read(ssh_localhost):
    with ssh_localhost.start_process("echo Hello World") as p:
        assert p.read(6, timeout=10.0) == b"Hello "
        # Short read at EOF returns what is available
        assert p.read(100, timeout=10.0) == b"World\n"
        assert p.read(1, timeout=10.0) == b""

    # Works with buffered data from expect
    with ssh_localhost.start_process("echo Hello World") as p:
        p.expect("Hello")
        assert p.read(100, timeout=10.0) == b" World\n"

    with ssh_localhost.start_process("cat") as p:
        with pytest.raises(TIMEOUT):
            p.read(1, timeout=2)

        p.write(b"ABC\n")
        assert p.read(3, timeout=10.0) == b"ABC"
        assert p.read(1) == b"\n"

def test_proxy_command_is_quoted(target, ssh_driver_mocked, mocker):
    # ssh runs ProxyCommand through the user's shell, so the proxy argv must be quoted
    # (as ProxyManager._get_connection does with shlex.join)
    proxy_cmd = [
        "ssh", "-x", "proxyhost", "--", "sudo", "--non-interactive",
        "labgrid-bound-connect", "eth0; touch /tmp/labgrid-test #", "1.2.3.4", "22",
    ]
    mocker.patch("labgrid.driver.sshdriver.proxymanager.get_command", return_value=proxy_cmd)
    popen = subprocess.Popen

    target.activate(ssh_driver_mocked)

    proxy_args = [
        arg
        for call in popen.call_args_list
        for arg in call.args[0]
        if isinstance(arg, str) and arg.startswith("ProxyCommand=")
    ]
    assert len(proxy_args) == 1
    assert "'eth0; touch /tmp/labgrid-test #'" in proxy_args[0]
