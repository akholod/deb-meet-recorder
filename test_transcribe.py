import unittest

from transcribe import is_noise, merge, render

ME, THEM = "Я", "Собеседники"


class Noise(unittest.TestCase):
    def test_stock_phrase_alone_is_noise(self):
        self.assertTrue(is_noise(" ¡Suscríbete!"))

    def test_subtitle_credits_are_noise(self):
        self.assertTrue(is_noise("Субтитры сделал DimaTorzok"))

    def test_stock_words_inside_real_speech_are_kept(self):
        self.assertFalse(is_noise("Спасибо за просмотр макета, давайте обсудим цвета"))

    def test_punctuation_only_is_noise(self):
        self.assertTrue(is_noise(" ... "))


class Merge(unittest.TestCase):
    def test_interleaves_tracks_by_start_time(self):
        out = merge(me=[(0, 2, "Привет")], them=[(3, 5, "Здравствуйте")])
        self.assertEqual(out, [(0, ME, "Привет"), (3, THEM, "Здравствуйте")])

    def test_drops_mic_echo_of_speakers(self):
        out = merge(me=[(10.5, 13.4, "давайте начнем встречу")],
                    them=[(10, 13, "Давайте начнём встречу.")])
        self.assertEqual(out, [(10, THEM, "Давайте начнём встречу.")])

    def test_drops_echo_fragment_of_longer_phrase(self):
        out = merge(me=[(7.5, 10.3, "el fin de semana")],
                    them=[(6.8, 14.1, "especialmente el fin de semana o el verano")])
        self.assertEqual(out, [(6.8, THEM, "especialmente el fin de semana o el verano")])

    def test_keeps_short_reply_over_other_speech(self):
        out = merge(me=[(10, 11, "Да.")], them=[(9, 13, "Мы перенесли релиз на пятницу")])
        self.assertEqual(out, [(9, THEM, "Мы перенесли релиз на пятницу"), (10, ME, "Да.")])

    def test_keeps_short_reply_that_repeats_a_word_of_the_question(self):
        out = merge(me=[(10, 11, "да")], them=[(9, 12, "вы согласны да или нет")])
        self.assertEqual(out, [(9, THEM, "вы согласны да или нет"), (10, ME, "да")])

    def test_keeps_same_words_said_later(self):
        out = merge(me=[(100, 102, "Да, согласен")], them=[(10, 12, "Да, согласен")])
        self.assertEqual(out, [(10, THEM, "Да, согласен"), (100, ME, "Да, согласен")])

    def test_keeps_overlapping_different_speech(self):
        out = merge(me=[(10, 12, "Подожди, у меня вопрос")], them=[(10, 13, "Итак, по бюджету")])
        self.assertEqual(out, [(10, ME, "Подожди, у меня вопрос"), (10, THEM, "Итак, по бюджету")])

    def test_joins_one_speaker_with_short_pause(self):
        out = merge(me=[(0, 2, "Раз."), (3, 4, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз. Два.")])

    def test_splits_at_five_second_pause(self):
        out = merge(me=[(0, 2, "Раз."), (7, 8, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз."), (7, ME, "Два.")])

    def test_other_speaker_breaks_paragraph(self):
        out = merge(me=[(0, 2, "Раз."), (3.5, 4, "Три.")], them=[(2.5, 3, "Два.")])
        self.assertEqual(out, [(0, ME, "Раз."), (2.5, THEM, "Два."), (3.5, ME, "Три.")])


class Render(unittest.TestCase):
    def test_formats_timestamp_and_speaker(self):
        self.assertEqual(render([(3725.9, ME, "Текст")]), "**[01:02:05] Я:** Текст\n")


if __name__ == "__main__":
    unittest.main()
