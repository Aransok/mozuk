from mozuk.cli import main


def test_unimplemented_command_exits_2():
    assert main(["doctor"]) == 2
