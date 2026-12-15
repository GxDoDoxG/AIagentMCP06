"""
answer_words.py  使用者回答用的字，全部放這裡 (要加字只改這個檔)

  YES / NO     「…對嗎？」的回答：y、yes 對；n、no 不對 (重打)
  CANCEL       不做了 (跟組員 precheck.CANCEL_WORDS 一樣；precheck.py 沒改，
               new_tools.ask_checked 把 n、no 換成 CANCEL_TEXT 再交給它)
  BACK         「同意嗎」時回上一步，把剛才回答過的問題重新問一次
  AGREE        「同意嗎」算同意的字
  REFUSE       「同意嗎」算不做的字 (可以直接打新內容的工具：打這些以外的字會當成新的內容)
  CANCEL_TEXT  交給 precheck 的「取消」；網頁等太久沒回答也是回傳這個 (routes_mcp)

用到的地方：new_tools.agreed、new_tools.ask_checked、new_tools.confirm_typed、
           new_tools.check_quotes、chat_service.guard、routes_mcp._Job.ask
"""
YES = {"y", "yes"}
NO = {"n", "no"}
CANCEL = {"取消", "cancel", "q"}
BACK = {"b", "back", "上一步"}
AGREE = YES | {"ok", "同意", "確認", "確定", "是", "好", "可以", "對"}
REFUSE = NO | CANCEL | {"不要", "不用", "算了", "不同意", "否"}
CANCEL_TEXT = "取消"


def word(answer) -> str:
    """比對用：去掉前後空白、英文轉小寫 (Y、YES 也算)"""
    return str(answer or "").strip().lower()