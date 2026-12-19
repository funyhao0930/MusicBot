import asyncio
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest import mock

import discord


class VoiceReconnectQueueTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import logging

        from musicbot.utils import _add_logger_level

        # MusicBot registers its extra log levels at startup, not on import.
        if not hasattr(logging.Logger, "everything"):
            _add_logger_level("EVERYTHING", 1)
        if not hasattr(logging.Logger, "noise"):
            _add_logger_level("NOISY", 4, func_name="noise")
        if not hasattr(logging.Logger, "ffmpeg"):
            _add_logger_level("FFMPEG", 5)
        if not hasattr(logging.Logger, "voicedebug"):
            _add_logger_level("VOICEDEBUG", 6)

    def _bot(self):
        from musicbot.bot import MusicBot

        bot = object.__new__(MusicBot)
        bot.players = {}
        bot._reconnect_snapshots = {}
        bot.aiolocks = defaultdict(asyncio.Lock)
        bot.config = SimpleNamespace(persistent_queue=False)
        return bot

    async def test_api_disconnect_keeps_queue_for_the_reconnect(self) -> None:
        bot = self._bot()
        channel = object.__new__(discord.VoiceChannel)
        channel.id = 20
        channel.name = "遊戲室"
        guild = SimpleNamespace(id=1, name="guild", voice_client=None)
        channel.guild = guild
        old_player = SimpleNamespace(
            current_entry="now",
            playlist=SimpleNamespace(entries=deque(["next"])),
            serialize=lambda sort_keys=False: '{"queue": "saved"}',
        )
        bot.players[1] = old_player
        bot.server_data = {1: SimpleNamespace(auto_join_channel=channel)}
        bot.get_guild = lambda gid: guild
        bot.get_channel = lambda cid: channel
        snapshots_at_reconnect = []

        async def disconnect_voice_client(target):
            bot.players.pop(target.id, None)

        async def get_player(target, create=False, *, deserialize=False):
            snapshots_at_reconnect.append(dict(bot._reconnect_snapshots))
            return SimpleNamespace(is_stopped=False)

        bot.disconnect_voice_client = disconnect_voice_client
        bot.get_player = get_player

        handled = await bot._handle_api_disconnect(SimpleNamespace(channel=channel))

        self.assertTrue(handled)
        self.assertEqual(snapshots_at_reconnect, [{1: '{"queue": "saved"}'}])

    async def _reconnect_with(self, old_player):
        bot = self._bot()
        channel = object.__new__(discord.VoiceChannel)
        channel.id = 20
        channel.name = "遊戲室"
        guild = SimpleNamespace(id=1, name="guild", voice_client=None)
        channel.guild = guild
        bot.players[1] = old_player
        bot.server_data = {1: SimpleNamespace(auto_join_channel=channel)}
        bot.get_guild = lambda gid: guild
        bot.get_channel = lambda cid: channel
        new_player = SimpleNamespace(is_stopped=True, start_paused=False, played=0)

        def play():
            new_player.played += 1

        new_player.play = play

        async def disconnect_voice_client(target):
            bot.players.pop(target.id, None)

        async def get_player(target, create=False, *, deserialize=False):
            return new_player

        bot.disconnect_voice_client = disconnect_voice_client
        bot.get_player = get_player
        await bot._handle_api_disconnect(SimpleNamespace(channel=channel))
        return new_player

    def _old_player(self, *, is_paused, paused_auto=False):
        return SimpleNamespace(
            current_entry="now",
            playlist=SimpleNamespace(entries=deque()),
            serialize=lambda sort_keys=False: "{}",
            is_paused=is_paused,
            paused_auto=paused_auto,
        )

    async def test_paused_player_comes_back_paused(self) -> None:
        new_player = await self._reconnect_with(self._old_player(is_paused=True))
        self.assertEqual(new_player.played, 1)
        self.assertTrue(new_player.start_paused)

    async def test_playing_player_keeps_playing(self) -> None:
        new_player = await self._reconnect_with(self._old_player(is_paused=False))
        self.assertEqual(new_player.played, 1)
        self.assertFalse(new_player.start_paused)

    async def test_auto_paused_player_is_left_to_auto_pause(self) -> None:
        new_player = await self._reconnect_with(
            self._old_player(is_paused=True, paused_auto=True)
        )
        self.assertFalse(new_player.start_paused)

    async def test_start_paused_pauses_the_new_playback(self) -> None:
        from musicbot.player import MusicPlayer, MusicPlayerState

        player = object.__new__(MusicPlayer)
        player.state = MusicPlayerState.STOPPED
        player.guild_or_net_unavailable = False
        player.start_paused = True
        player._volume = 0.5
        player._play_lock = asyncio.Lock()
        player._current_player = None
        player._current_entry = None
        player._events = defaultdict(list)
        entry = SimpleNamespace(
            filename="song.opus",
            start_time=93.0,
            playback_speed=1.0,
            aoptions="-vn",
            boptions="-ss 93",
        )

        async def get_next_entry():
            return entry

        player.playlist = SimpleNamespace(
            peek=lambda: entry, get_next_entry=get_next_entry
        )
        calls = []
        player.voice_client = SimpleNamespace(
            play=lambda source, after=None: calls.append("play"),
            pause=lambda: calls.append("pause"),
        )
        events = []
        player.emit = lambda event, **kw: events.append(event)
        player._kill_current_player = lambda: None

        with mock.patch("musicbot.player.FFmpegPCMAudio"), mock.patch(
            "musicbot.player.PCMVolumeTransformer"
        ), mock.patch("musicbot.player.SourcePlaybackCounter"), mock.patch(
            "musicbot.player.Thread"
        ), mock.patch("musicbot.player.URLPlaylistEntry", SimpleNamespace), mock.patch(
            "musicbot.player.LocalFilePlaylistEntry", SimpleNamespace
        ):
            await player._play()

        self.assertEqual(calls[:2], ["play", "pause"])
        self.assertTrue(player.is_paused)
        self.assertFalse(player.start_paused)
        self.assertEqual(events, ["play", "pause"])

    async def test_new_player_restores_the_snapshot_once(self) -> None:
        bot = self._bot()
        bot._reconnect_snapshots[1] = '{"queue": "saved"}'
        voice_client = object.__new__(discord.VoiceClient)
        channel = SimpleNamespace(guild=SimpleNamespace(id=1))

        async def get_voice_client(target):
            return voice_client

        bot.get_voice_client = get_voice_client
        restored = SimpleNamespace(playlist=["a", "b"])
        restored.on = lambda event, handler: restored

        with mock.patch("musicbot.bot.Playlist"), mock.patch(
            "musicbot.bot.MusicPlayer.from_json", return_value=restored
        ) as from_json:
            player = await bot.get_player(channel, create=True, deserialize=True)

        self.assertIs(player, restored)
        self.assertIs(bot.players[1], restored)
        self.assertEqual(from_json.call_args.args[0], '{"queue": "saved"}')
        self.assertEqual(bot._reconnect_snapshots, {})


if __name__ == "__main__":
    unittest.main()
